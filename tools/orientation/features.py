"""Frozen DINOv2 tokens for orientation-v2, stored once so the head trains in minutes on a CPU.

    uv run python tools/orientation/features.py --cache DIR --backbone B.onnx --split test \
        --limit 1000 [--shard 0/2] [--threads 2]

Runs in the repo env with the API's own preprocessing (`embeddings.prep`). Per view and quarter
turn it keeps CLS and the 16 x 16 patch tokens averaged to a 4 x 4 grid: 17 x C, float16
(`imaging.pool_tokens`). Views, test: every photo clean and with the old-print look (seed = its
index, as in evaluate.py); train: one random crop, mirror and, on 60 %, the old-print look. Each
view at the 4 turns of its 224 px squash in one batch, as the API's 4-turn average runs it.
Chunks of 256 photos in DIR/features/<backbone>/<split>/, resumable; shards split the chunks.
"""

import argparse
import csv
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from augment import degrade
from immascan_api import embeddings
from immascan_api.imaging import pool_tokens

ATTRIBUTION = Path(__file__).resolve().parents[2] / "models" / "orientation" / "images.csv"
CHUNK = 256
cv2.setNumThreads(1)


def ids(split: str) -> list[str]:
    return [r["image_id"] for r in csv.DictReader(ATTRIBUTION.open()) if r["split"] == split]


def views(img: np.ndarray, n: int, train: bool) -> list[tuple[np.ndarray, bool]]:
    """Prepped 224 px inputs of photo n (index in its split), upright, and whether each has the
    old-print look. test: clean and degraded. train: one random crop, mirror and, on 60 %, the
    old-print look."""
    if not train:
        old = degrade(img, np.random.default_rng(n))
        return [(embeddings.prep(np.ascontiguousarray(v[..., ::-1])), v is old) for v in (img, old)]
    rng = np.random.default_rng(1_000_000 + n)
    h, w = img.shape[:2]
    ch, cw = (int(s * rng.uniform(0.75, 1)) for s in (h, w))
    y, x = rng.integers(0, h - ch + 1), rng.integers(0, w - cw + 1)
    v = np.ascontiguousarray(img[y : y + ch, x : x + cw])
    v = v[:, ::-1] if rng.random() < 0.5 else v  # a mirror stays upright
    old = rng.random() < 0.6
    v = degrade(np.ascontiguousarray(v), rng) if old else v
    return [(embeddings.prep(np.ascontiguousarray(v[..., ::-1])), old)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--backbone", type=Path, required=True)
    ap.add_argument("--split", required=True)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--shard", default="0/1")
    ap.add_argument("--threads", type=int, default=2)
    a = ap.parse_args()
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = a.threads
    session = ort.InferenceSession(str(a.backbone), opts, providers=["CPUExecutionProvider"])
    names = ids(a.split)[: a.limit or None]
    out = a.cache / "features" / a.backbone.stem / a.split
    out.mkdir(parents=True, exist_ok=True)
    me, of = map(int, a.shard.split("/"))
    for c, start in enumerate(range(0, len(names), CHUNK)):
        dst = out / f"{start:06d}.npz"
        if c % of != me or dst.exists():
            continue
        t, feats, flags = time.time(), [], []
        chunk = names[start : start + CHUNK]
        for n, name in enumerate(chunk, start):
            path = str(a.cache / "images" / f"{name}.jpg")
            img = cv2.imread(path, cv2.IMREAD_IGNORE_ORIENTATION | 1)
            groups, flag = [], []
            for v, old in views(img, n, a.split == "train"):
                # one batch = the 4 turns of one view, as the API runs it: the 8-bit export
                # quantizes per batch, so other batch mates change the tokens
                x = np.stack([np.rot90(v, k) for k in range(4)]).transpose(0, 3, 1, 2)
                groups.append(session.run(None, {"pixel_values": np.ascontiguousarray(x)})[0])
                flag += [old] * 4
            feats.append(pool_tokens(np.concatenate(groups)).astype(np.float16))
            flags.append(flag)
        part = dst.with_suffix(".part.npz")
        np.savez(part, feats=np.stack(feats), degraded=np.array(flags), ids=np.array(chunk))
        part.rename(dst)
        print(f"{a.split} {start}: {len(chunk)} photos, {time.time() - t:.0f} s", flush=True)


if __name__ == "__main__":
    main()
