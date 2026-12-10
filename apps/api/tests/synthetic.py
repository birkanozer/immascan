"""Synthetic flatbed pages for the split tests: prints with white borders, a thin edge shadow,
on a lid or a dark sheet. Numbers follow a real 300 dpi page: lid clipped at 255, border paper
around 240, a ~1 px darker line along the paper edge."""

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from immascan_api import imaging
from numpy.typing import NDArray

Colour = tuple[int, int, int]
Quad = NDArray[np.float32]


@dataclass
class Print:
    cx: float
    cy: float
    w: float  # page px, before rotation
    h: float
    angle: float = 0.0  # degrees, clockwise on screen (y down), like CSS and cv2.boxPoints
    border: int = 30  # white paper margin in px, 0 = borderless
    seed: int = 0
    sky: int | None = None  # flat grey level for the top half of the picture (lid-coloured sky)
    image: Path | None = None  # a real picture (public domain) instead of the generated one


def corners(cx: float, cy: float, w: float, h: float, angle: float) -> Quad:
    return imaging.corners({"cx": cx, "cy": cy, "w": w, "h": h, "angle": angle})


def _content(w: int, h: int, seed: int) -> NDArray[np.uint8]:
    rng = np.random.default_rng(seed)
    a, b = rng.integers(30, 220, 3), rng.integers(30, 220, 3)
    ramp = np.linspace(0, 1, h, dtype=np.float32)[:, None, None]
    img = (a * (1 - ramp) + b * ramp).astype(np.uint8) * np.ones((1, w, 1), np.uint8)
    for _ in range(8):
        x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
        colour = tuple(int(c) for c in rng.integers(0, 256, 3))
        if rng.random() < 0.5:
            cv2.rectangle(img, (x, y), (x + w // 5, y + h // 6), colour, -1)
        else:
            cv2.circle(img, (x, y), min(w, h) // 8, colour, -1)
    noise = rng.normal(0, 6, img.shape)
    return np.clip(img + noise, 0, 255).astype(np.uint8)


def _print_image(p: Print, paper: Colour) -> NDArray[np.uint8]:
    w, h = round(p.w), round(p.h)
    img = np.empty((h, w, 3), np.uint8)
    img[:] = paper
    b = p.border
    if p.image:  # shortcut: stretched to the print, give the print the picture's aspect ratio
        pic = cv2.resize(
            cv2.imread(str(p.image)), (w - 2 * b, h - 2 * b), interpolation=cv2.INTER_AREA
        )
    else:
        pic = _content(w - 2 * b, h - 2 * b, p.seed)
    img[b : h - b, b : w - b] = pic
    if p.sky is not None:
        img[b : h // 2, b : w - b] = p.sky
    if b:  # the thin dark frame line real prints have around the picture
        cv2.rectangle(img, (b, b), (w - b - 1, h - b - 1), (40, 50, 70), 1)
    return img


def page(
    path: Path,
    prints: list[Print],
    size: tuple[int, int] = (1800, 2400),
    lid: Colour = (255, 255, 255),
    lid_noise: float = 0.5,
    paper: Colour = (240, 240, 238),
    paper_noise: float = 2.0,
    shadow: int = 45,
    jpeg: int | None = None,
    bits: int = 8,
) -> list[Quad]:
    """Write the page to `path` (BGR via OpenCV; `bits=16` writes a 16-bit TIFF) and return
    each print's visible outline (its quad clipped to the page)."""
    width, height = size
    canvas = np.empty((height, width, 3), np.uint8)
    canvas[:] = lid
    noise = np.zeros((height, width, 3), np.int16)
    cv2.randn(noise, 0, lid_noise)
    covered = np.zeros((height, width), np.uint8)
    out, quads = [], []
    for p in prints:
        img = _print_image(p, paper)
        quad = corners(p.cx, p.cy, p.w, p.h, p.angle)
        src = np.array([[0, 0], [p.w, 0], [p.w, p.h]], np.float32)
        m = cv2.getAffineTransform(src, quad[:3])
        warped = cv2.warpAffine(img, m, size, flags=cv2.INTER_LINEAR)
        alpha = cv2.warpAffine(np.full(img.shape[:2], 255, np.uint8), m, size)
        a = alpha[..., None].astype(np.float32) / 255
        canvas[:] = (warped * a + canvas * (1 - a)).astype(np.uint8)
        covered |= alpha
        quads.append(quad)
        whole = np.array([[0, 0], [width, 0], [width, height], [0, height]], np.float32)
        _, visible = cv2.intersectConvexConvex(quad, whole)
        out.append(visible.reshape(-1, 2))
    for quad in quads if shadow else []:  # one-sided lamp: right and bottom edges cast a line
        dark = tuple(max(0, c - shadow) for c in paper)
        for i, j in ((1, 2), (2, 3)):
            cv2.line(canvas, tuple(np.round(quad[i]).astype(int)),
                     tuple(np.round(quad[j]).astype(int)), dark, 1, cv2.LINE_AA)  # fmt: skip
    paper_noise_img = np.zeros_like(noise)
    cv2.randn(paper_noise_img, 0, paper_noise)
    noise = np.where(covered[..., None] > 0, paper_noise_img, noise)
    canvas = np.clip(canvas.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    bgr = canvas[..., ::-1]
    if bits == 16:
        bgr = bgr.astype(np.uint16) * 257
    params = [cv2.IMWRITE_JPEG_QUALITY, jpeg] if jpeg else []
    assert cv2.imwrite(str(path), bgr, params)
    return out


def iou(rect: dict[str, float], truth: Quad) -> float:
    """Intersection over union of a detected rect (cx, cy, w, h, angle) and a true outline.
    Rasterised at 1/4 px: intersectConvexConvex breaks on shared edges (prints at the page edge)."""
    polys = [corners(rect["cx"], rect["cy"], rect["w"], rect["h"], rect["angle"]), truth]
    lo = np.floor(np.minimum(*(p.min(0) for p in polys))) - 2
    hi = np.ceil(np.maximum(*(p.max(0) for p in polys))) + 2
    size = tuple(((hi - lo) * 4).astype(int)[::-1])
    a, b = (np.zeros(size, np.uint8) for _ in polys)
    for m, p in zip((a, b), polys, strict=True):
        cv2.fillPoly(m, [np.round((p - lo) * 4 * 8).astype(np.int32)], 1, shift=3)
    return float((a & b).sum() / (a | b).sum())
