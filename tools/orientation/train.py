"""Fine-tune MobileNetV3-Small to tell 0/90/180/270 and export it as ONNX.

    .venv/bin/python train.py --cache DIR --out orientation-v1.onnx

Labels are free: an upright photo turned counter-clockwise by k quarter turns (np.rot90) is
class k, i.e. "turn it k * 90 deg clockwise to make it upright", the API's `rotation` / 90.
ONNX contract: input `image` uint8 N x 224 x 224 x 3 RGB (the photo squashed to 224, aspect
ignored), output `probs` float32 N x 4. Normalisation lives inside the graph.
"""

import argparse
import csv
import hashlib
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")  # loader workers: one thread each

import cv2
import numpy as np
import torch
import torchvision
from augment import degrade
from torch import nn
from torch.utils.data import DataLoader, Dataset

SIZE = 224
cv2.setNumThreads(1)
ATTRIBUTION = Path(__file__).resolve().parents[2] / "models" / "orientation" / "images.csv"


def prep(bgr: np.ndarray) -> np.ndarray:
    """Same as the API: squash to 224 x 224 (INTER_AREA), BGR -> RGB."""
    return np.ascontiguousarray(
        cv2.resize(bgr, (SIZE, SIZE), interpolation=cv2.INTER_AREA)[..., ::-1]
    )


def ids(split: str) -> list[str]:
    return [r["image_id"] for r in csv.DictReader(ATTRIBUTION.open()) if r["split"] == split]


def squashed(images: Path, split: str) -> Path:
    """The split's photos squashed to 224 x 224 (BGR) in one .npy beside the images, decoded
    once: per-sample decoding made the CPU, not the GPU, set the pace."""
    names = ids(split)
    tag = hashlib.sha256(" ".join(names).encode()).hexdigest()[:8]
    path = images.parent / f"{split}-{SIZE}-{tag}.npy"
    if not path.exists():
        part = path.with_suffix(".part.npy")
        arr = np.lib.format.open_memmap(part, "w+", np.uint8, (len(names), SIZE, SIZE, 3))

        def one(n: int) -> None:
            img = cv2.imread(str(images / f"{names[n]}.jpg"), cv2.IMREAD_IGNORE_ORIENTATION | 1)
            arr[n] = cv2.resize(img, (SIZE, SIZE), interpolation=cv2.INTER_AREA)

        with ThreadPoolExecutor(8) as pool:
            list(pool.map(one, range(len(names))))
        arr.flush()
        del arr
        part.rename(path)
    return path


class Turns(Dataset[tuple[torch.Tensor, int]]):
    """train: one random turn per image and epoch. eval: every image at all 4 turns, the
    degraded half with a fixed seed per item."""

    def __init__(self, images: Path, split: str, train: bool, degraded: bool = False) -> None:
        self.path, self.arr = squashed(images, split), None  # opened per worker, not pickled
        self.n = len(ids(split))
        self.train, self.degraded = train, degraded

    def __len__(self) -> int:
        return self.n * (1 if self.train else 4)

    def __getitem__(self, i: int) -> tuple[torch.Tensor, int]:
        if self.arr is None:
            self.arr = np.load(self.path, mmap_mode="r")
        if self.train:
            rng = np.random.default_rng()
            img = self.arr[i]
            c = rng.uniform(0.75, 1, 2)
            ch, cw = int(SIZE * c[0]), int(SIZE * c[1])
            y, x = rng.integers(0, SIZE - ch + 1), rng.integers(0, SIZE - cw + 1)
            img = cv2.resize(
                img[y : y + ch, x : x + cw], (SIZE, SIZE), interpolation=cv2.INTER_AREA
            )
            img = img[:, ::-1] if rng.random() < 0.5 else img  # a mirror stays upright
            img = degrade(np.ascontiguousarray(img), rng) if rng.random() < 0.6 else img
            k = int(rng.integers(4))
        else:
            k, rng = i % 4, np.random.default_rng(i // 4)
            img = np.array(self.arr[i // 4])
            img = degrade(img, rng) if self.degraded else img
        return torch.from_numpy(prep(np.ascontiguousarray(np.rot90(img, k)))), k


class Net(nn.Module):
    """uint8 NHWC RGB in, probabilities out: the API needs no torch knowledge."""

    def __init__(self) -> None:
        super().__init__()
        w = torchvision.models.MobileNet_V3_Small_Weights.IMAGENET1K_V1
        self.body = torchvision.models.mobilenet_v3_small(weights=w)
        self.body.classifier[3] = nn.Linear(self.body.classifier[3].in_features, 4)
        self.register_buffer("mean", torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1) * 255)
        self.register_buffer("std", torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1) * 255)

    def logits(self, x: torch.Tensor) -> torch.Tensor:
        x = (x.permute(0, 3, 1, 2).float() - self.mean) / self.std
        return self.body(x)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.logits(x).softmax(1)


def accuracy(net: Net, data: Dataset[tuple[torch.Tensor, int]]) -> float:
    net.eval()
    right = n = 0
    with torch.no_grad():
        for x, y in DataLoader(data, batch_size=256, num_workers=4):
            right += int((net.logits(x.cuda()).argmax(1).cpu() == y).sum())
            n += len(y)
    return right / n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--epochs", type=int, default=10)
    ap.add_argument("--lr", type=float, default=5e-4)
    a = ap.parse_args()
    torch.manual_seed(9)
    images = a.cache / "images"
    train = DataLoader(
        Turns(images, "train", True), batch_size=128, shuffle=True, num_workers=4,
        drop_last=True, persistent_workers=True,
    )  # fmt: skip
    val, val_old = Turns(images, "val", False), Turns(images, "val", False, degraded=True)
    net = Net().cuda()  # fp32: GTX 16xx cards are known to NaN under half precision
    opt = torch.optim.AdamW(net.parameters(), lr=a.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, a.lr, total_steps=a.epochs * len(train))
    best, ckpt = -1.0, a.cache / "best.pt"
    for epoch in range(a.epochs):
        net.train()
        t = mark = time.time()
        wait = 0.0  # time blocked on the loader, vs the GPU step
        for step, (x, y) in enumerate(train, 1):
            wait += time.time() - mark
            loss = nn.functional.cross_entropy(net.logits(x.cuda()), y.cuda())
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
            if step % 100 == 0:
                torch.cuda.synchronize()
                rate = step * len(y) / (time.time() - t)
                print(
                    f"  {step}/{len(train)} {rate:.0f} img/s, loader wait {wait:.0f} s", flush=True
                )
            mark = time.time()
        acc, acc_old = accuracy(net, val), accuracy(net, val_old)
        print(
            f"{time.strftime('%H:%M')} epoch {epoch} loss {loss.item():.3f} "
            f"val {acc:.4f} degraded {acc_old:.4f}",
            flush=True,
        )
        if acc + acc_old > best:
            best = acc + acc_old
            torch.save(net.state_dict(), ckpt)
    net.load_state_dict(torch.load(ckpt, weights_only=True))
    net.cpu().eval()
    torch.onnx.export(
        net, (torch.zeros(1, SIZE, SIZE, 3, dtype=torch.uint8),), str(a.out), opset_version=17,
        input_names=["image"], output_names=["probs"], dynamo=False,
        dynamic_axes={"image": {0: "n"}, "probs": {0: "n"}},
    )  # fmt: skip
    print("wrote", a.out)


if __name__ == "__main__":
    main()
