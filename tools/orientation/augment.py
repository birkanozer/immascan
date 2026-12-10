"""Old-print look for training and the degraded test (numpy + OpenCV only, both envs)."""

import cv2
import numpy as np
from numpy.typing import NDArray

SEPIA = np.array([[0.272, 0.534, 0.131], [0.349, 0.686, 0.168], [0.393, 0.769, 0.189]])  # BGR


def degrade(bgr: NDArray[np.uint8], rng: np.random.Generator) -> NDArray[np.uint8]:
    """Some of: black and white, sepia, fade, colour cast, scan blur, grain, paper border, a
    leftover tilt, JPEG. The picture stays upright."""
    img = bgr.astype(np.float32)
    if rng.random() < 0.35:
        img = np.repeat(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)[..., None], 3, 2)
    if rng.random() < 0.5:
        a = rng.uniform(0.3, 1)
        img = (1 - a) * img + a * (img @ SEPIA.T)
    if rng.random() < 0.6:  # faded: blacks lift towards a warm paper tone
        c = rng.uniform(0.5, 0.9)
        img = c * img + (1 - c) * rng.uniform([170, 190, 200], [235, 240, 250])
    if rng.random() < 0.3:  # dyes age unevenly: the classic red or yellow shift
        img = img * rng.uniform(0.8, 1.2, 3)
    if rng.random() < 0.4:
        img = cv2.GaussianBlur(img, (0, 0), rng.uniform(0.5, 1.5))
    if rng.random() < 0.5:
        img = img + rng.normal(0, rng.uniform(3, 12), img.shape[:2])[..., None]
    if rng.random() < 0.4:  # the cut includes the paper border
        h, w = img.shape[:2]
        t, b, lt, r = (int(s * rng.uniform(0.02, 0.08)) for s in (h, h, w, w))
        colour = rng.uniform([200, 215, 225], [245, 250, 255]).tolist()
        img = cv2.copyMakeBorder(img, t, b, lt, r, cv2.BORDER_CONSTANT, value=colour)
    if rng.random() < 0.2:  # deskew is good, not perfect
        h, w = img.shape[:2]
        m = cv2.getRotationMatrix2D((w / 2, h / 2), rng.uniform(-1.5, 1.5), 1)
        img = cv2.warpAffine(img, m, (w, h), borderMode=cv2.BORDER_REPLICATE)
    out = np.clip(img, 0, 255).astype(np.uint8)
    if rng.random() < 0.3:
        q = int(rng.integers(40, 85))
        out = cv2.imdecode(cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, q])[1], 1)
    return out
