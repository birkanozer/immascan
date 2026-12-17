"""Image embeddings for near-duplicates: one unit vector per photo as shown, found again after a
rescan that is turned, cropped a little, recoloured or recompressed (pHash misses those). Every
vector is stored with its model id and only vectors of the same model are compared, so a later
model (m15) can replace this one; photos then get new vectors at their next render."""

import hashlib
from functools import cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray

from immascan_api import imaging

# DINOv2 ViT-S/14 with registers (Apache-2.0), the onnx-community 8-bit export; weights/SOURCES.md
MODEL_FILE = "dinov2_with_registers_small_quantized.onnx"
MODEL_SHA256 = "d7d5064eb17fd64cc6d1823198939180dd0ee7d274f78a12b9d6463037afacf9"
MODEL_ID = "dinov2-reg-s14-q8"  # file and preprocessing: a change here is a new model id
SIDE = 224  # the whole photo squashed to this square: a centre crop would drop crop changes
MEAN = np.array([0.485, 0.456, 0.406], np.float32)  # ImageNet, as DINOv2 was trained
STD = np.array([0.229, 0.224, 0.225], np.float32)
DUPLICATE, POSSIBLE = 0.85, 0.80  # cosine limits, the best quarter turn


@cache
def _pinned(path: Path) -> bool:  # read once per file, not per photo
    return hashlib.sha256(path.read_bytes()).hexdigest() == MODEL_SHA256


def available() -> bool:
    """The weights are there and match their pin (else duplicates use the hashes only)."""
    path = imaging.weights_file(MODEL_FILE)
    return path is not None and _pinned(path)


@cache
def _session(path: Path) -> Any:
    import onnxruntime as ort  # only when needed: ~40 MB the API process need not hold

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2  # Pi: leave cores to the rest
    return ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])


def prep(rgb: NDArray[np.uint8]) -> NDArray[np.float32]:
    """The photo (RGB, any size) as the model reads it: squashed to SIDE x SIDE, normalised, HWC."""
    small = cv2.resize(rgb, (SIDE, SIDE), interpolation=cv2.INTER_AREA)
    return np.asarray((small / np.float32(255) - MEAN) / STD, np.float32)


def tokens(x: NDArray[np.float32]) -> NDArray[np.float32] | None:
    """Last-layer tokens of N prepped inputs (N x SIDE x SIDE x 3): N x 261 x 384, i.e. CLS, 4
    registers, then the 16 x 16 patches row by row. None without the weights."""
    if not available():
        return None
    session = _session(imaging.weights_file(MODEL_FILE))
    x = np.ascontiguousarray(x.transpose(0, 3, 1, 2))
    return np.asarray(session.run(None, {"pixel_values": x})[0], np.float32)


def embed(rgb: NDArray[np.uint8]) -> NDArray[np.float32] | None:
    """Unit CLS vectors of the photo (RGB, any size) and its three other quarter turns, shape
    (4, 384), row k turned 90k° clockwise; row 0 is the one stored. None without the weights."""
    x = prep(rgb)
    if (t := tokens(np.stack([np.rot90(x, -k) for k in range(4)]))) is None:
        return None
    cls = t[:, 0]
    return np.asarray(cls / np.linalg.norm(cls, axis=1, keepdims=True), np.float32)
