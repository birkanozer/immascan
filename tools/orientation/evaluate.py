"""Held-out accuracy through the API's own code path (imaging.orientation_probs, onnxruntime).

    uv run python tools/orientation/evaluate.py --cache DIR --model orientation-v1.onnx
    uv run python tools/orientation/evaluate.py --cache DIR --model orientation-v2.npz --limit 64

v2 (a head .npz) needs the DINOv2 weights beside it. v2 costs ~30x v1 per photo on the CPU, so
its full-set numbers come from train_head.py's stored features; this checks them on a subset.

Runs in the repo env (immascan_api), not the training venv. Every test image at all 4 turns,
clean and with the old-print look (fixed seed per image, as in training's validation).
"""

import argparse
import csv
import hashlib
import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from augment import degrade
from immascan_api import imaging

ATTRIBUTION = Path(__file__).resolve().parents[2] / "models" / "orientation" / "images.csv"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("--split", default="test")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    # point the API at the candidate and pin it, so the production function loads it; the
    # other version is switched off
    os.environ["IMMASCAN_WEIGHTS_DIR"] = str(a.model.parent)
    sha = hashlib.sha256(a.model.read_bytes()).hexdigest()
    if a.model.suffix == ".npz":
        imaging.ORIENT_HEAD, imaging.ORIENT_HEAD_SHA256 = a.model.name, sha
        imaging.ORIENT_MODEL = "absent"
        os.environ["IMMASCAN_ORIENTATION"] = "v2"
    else:
        imaging.ORIENT_MODEL, imaging.ORIENT_MODEL_SHA256 = a.model.name, sha
        os.environ["IMMASCAN_ORIENTATION"] = "v1"
    ids = [r["image_id"] for r in csv.DictReader(ATTRIBUTION.open()) if r["split"] == a.split]
    ids = ids[: a.limit or None]
    for degraded in (False, True):
        right = sure = sure_right = 0
        took = 0.0
        for n, i in enumerate(ids):
            img = cv2.imread(
                str(a.cache / "images" / f"{i}.jpg"), cv2.IMREAD_IGNORE_ORIENTATION | 1
            )
            img = degrade(img, np.random.default_rng(n)) if degraded else img
            for k in range(4):
                t = time.perf_counter()
                probs = imaging.orientation_probs(np.ascontiguousarray(np.rot90(img, k)))
                took += time.perf_counter() - t
                assert probs is not None
                ok = int(probs.argmax()) == k
                right += ok
                if probs.max() >= imaging.ORIENT_SURE:
                    sure += 1
                    sure_right += ok
        total = 4 * len(ids)
        print(
            f"{'degraded' if degraded else 'clean'}: {len(ids)} images x 4, "
            f"accuracy {right / total:.4f}, sure (p>={imaging.ORIENT_SURE}) {sure / total:.4f} "
            f"of them right {sure_right / max(sure, 1):.4f}, wrong and sure "
            f"{(sure - sure_right) / total:.4f}, {1000 * took / total:.1f} ms/photo"
        )


if __name__ == "__main__":
    main()
