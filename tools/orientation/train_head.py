"""Train the orientation-v2 head on stored DINOv2 features (features.py), write it as .npz.

    venv/bin/python train_head.py --features DIR/features/<backbone> [--head linear] [--out H.npz]

CPU only, minutes (the training venv: torch, numpy). The head scores how upright one view looks:
a scalar from `imaging.pool_tokens`'s 17 x C, flattened (`linear`, or `mlp` with one hidden ReLU
layer). The API scores the 4 quarter turns of a photo in one batch and takes a softmax over them;
training does the same, cross-entropy on the upright turn. That beat a 4-class head with the
4-turn average by 3-4 points at the same data (reports/*_orientation-v2). A temperature fitted on
val (lowest NLL) is folded into the last layer. The .npz holds w0, b0, w1, b1, ... (float32, ReLU
between layers), which `imaging.orientation_probs` applies in numpy. Prints accuracy, clean and
old-print look apart, with the unsure / wrong-and-sure share at a few thresholds, on val (or a
held-out tenth of train when there is no val) and on test.
"""

import argparse
from pathlib import Path

import numpy as np
import torch
from torch import nn


def load(folder: Path, limit: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """feats (photos, views, 17, C) float16 and old-print flags (photos, views); view v is the
    photo turned v % 4 quarter turns counter-clockwise, views in groups of 4 turns."""
    parts = [np.load(f) for f in sorted(folder.glob("[0-9]*[0-9].npz"))]
    if not parts:
        raise SystemExit(f"no features in {folder}")
    feats = np.concatenate([p["feats"] for p in parts])
    flags = np.concatenate([p["degraded"] for p in parts])
    return feats[: limit or None], flags[: limit or None]


def groups(feats: np.ndarray, flags: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(photos x groups, 4, 17, C) and one flag per group of 4 turns."""
    return feats.reshape(-1, 4, *feats.shape[2:]), flags[:, ::4].reshape(-1)


def make(kind: str, c: int) -> nn.Sequential:
    if kind == "linear":
        return nn.Sequential(nn.Flatten(), nn.Linear(17 * c, 1))
    return nn.Sequential(nn.Flatten(), nn.Dropout(0.3), nn.Linear(17 * c, 256), nn.ReLU(),
                         nn.Dropout(0.3), nn.Linear(256, 1))  # fmt: skip


def scores(net: nn.Module, x: np.ndarray) -> np.ndarray:
    """Uprightness of each turn: (groups, 4)."""
    net.eval()
    with torch.no_grad():
        flat = torch.from_numpy(x.reshape(-1, *x.shape[2:]).astype(np.float32))
        return torch.cat([net(b) for b in flat.split(4096)]).numpy().reshape(-1, 4)


def softmax(s: np.ndarray, t: float) -> np.ndarray:
    e = np.exp((s - s.max(1, keepdims=True)) / t)
    return e / e.sum(1, keepdims=True)


def wrong_sure(s: np.ndarray, t: float, th: float) -> float:
    p = softmax(s, t)
    return float(((p.max(1) >= th) & (p.argmax(1) != 0)).mean())


def report(name: str, s: np.ndarray, flags: np.ndarray, t: float) -> None:
    """Every turn of a photo sees the same 4 views (one batch) and so gets the same answer:
    right when turn 0, the upright one, scores highest."""
    p = softmax(s, t)
    right, top = p.argmax(1) == 0, p.max(1)
    for cond in (False, True):
        m = flags == cond
        cells = [f"{name} {'degraded' if cond else 'clean':8} n={m.sum():5}",
                 f"acc {right[m].mean():.4f}"]  # fmt: skip
        for th in (0.8, 0.9, 0.95):
            sure = top[m] >= th
            cells.append(f"p>={th}: unsure {1 - sure.mean():.3f} wrong-sure "
                         f"{(sure & ~right[m]).mean():.4f}")  # fmt: skip
        print("  ".join(cells), flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--features", type=Path, required=True)
    ap.add_argument("--head", default="linear", choices=("linear", "mlp"))
    ap.add_argument("--train-limit", type=int, default=0)
    ap.add_argument("--test-limit", type=int, default=0)
    ap.add_argument("--epochs", type=int, default=30)
    ap.add_argument("--lr", type=float, default=1e-3)
    ap.add_argument("--wd", type=float, default=1e-2)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--wrong-sure", type=float, default=0.005)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    torch.set_num_threads(a.threads)
    torch.manual_seed(9)
    feats, flags = load(a.features / "train", a.train_limit)
    if (a.features / "val").is_dir():
        val = groups(*load(a.features / "val"))
    else:  # shortcut: a tenth of train (same authors possible), for choosing a head only
        cut = len(feats) * 9 // 10
        val, feats = groups(feats[cut:], flags[cut:]), feats[:cut]
    c = feats.shape[-1]
    x = torch.from_numpy(feats)  # float16, cast per batch
    net = make(a.head, c)
    opt = torch.optim.AdamW(net.parameters(), lr=a.lr, weight_decay=a.wd)
    batch = 64
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, a.lr, total_steps=a.epochs * (len(x) // batch))
    for epoch in range(a.epochs):
        net.train()
        order = torch.randperm(len(x))
        for i in range(len(x) // batch):
            b = x[order[i * batch : (i + 1) * batch]].float()
            s = net(b.reshape(-1, *b.shape[2:])).reshape(-1, 4)
            loss = nn.functional.cross_entropy(s, torch.zeros(len(b), dtype=torch.long))
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
        if epoch % 10 == 9:
            acc = (scores(net, val[0]).argmax(1) == 0).mean()
            print(f"epoch {epoch} loss {loss.item():.3f} val {acc:.4f}", flush=True)
    vs = scores(net, val[0])
    temps = np.exp(np.linspace(np.log(0.25), np.log(8), 61))
    t = float(min(temps, key=lambda t: -np.log(softmax(vs, t)[:, 0] + 1e-12).mean()))
    # the API's unsure cut (0.9) is shared with v1: no more confident errors than v1's ~0.5 %,
    # clean and old-print look apart
    while max(wrong_sure(vs[val[1] == c], t, 0.9) for c in (False, True)) > a.wrong_sure:
        t *= 1.05
    print(f"temperature {t:.3f} (lowest val NLL, raised to wrong-and-sure <= {a.wrong_sure})")
    report(f"{a.head} val ", vs, val[1], t)
    if (a.features / "test").is_dir():
        test = groups(*load(a.features / "test", a.test_limit))
        report(f"{a.head} test", scores(net, test[0]), test[1], t)
    if a.out:
        layers = [m for m in net if isinstance(m, nn.Linear)]
        arrays = {}
        for i, m in enumerate(layers):
            w, b = m.weight.detach().numpy().T, m.bias.detach().numpy()
            if i == len(layers) - 1:  # the temperature, folded in
                w, b = w / t, b / t
            arrays[f"w{i}"], arrays[f"b{i}"] = w.astype(np.float32), b.astype(np.float32)
        np.savez(a.out, **arrays)
        print("wrote", a.out)


if __name__ == "__main__":
    main()
