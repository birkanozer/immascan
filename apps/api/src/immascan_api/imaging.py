"""Page and photo image work. Full-resolution pixels stay in pyvips (streamed); NumPy/OpenCV
only ever see the preview or a downscaled photo."""

import hashlib
import logging
import os
import time
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pyvips
from numpy.typing import NDArray

from immascan_api import decode, lowmem
from immascan_api.config import Settings
from immascan_api.jobs import JobError
from immascan_api.models import Photo

log = logging.getLogger(__name__)


def open_image(path: Path, access: str = "sequential") -> pyvips.Image:
    """`decode.open_image`; JobError `unsupported_image` for anything but a JPEG, PNG or TIFF."""
    try:
        return decode.open_image(path, access)
    except decode.Unusable as e:
        raise JobError("unsupported_image") from e


def open_master(
    path: Path, access: str = "sequential", long_side: int | None = None
) -> pyvips.Image:
    """Open a `photos.master_path`: the only way to do it. The file of a disc photo
    (`original-*`, never rewritten) comes back `decode.upright`; `long_side` saves decoding when
    not every pixel is needed. A photo cut from a scan opens as it is, `long_side` ignored."""
    if path.name.startswith("original-"):
        try:
            return decode.upright(path, access, long_side)
        except decode.Unusable as e:
            raise JobError("unsupported_image") from e
    return open_image(path, access)


def page_dpi(page: pyvips.Image, dpi: int | None) -> float:
    """The scan's dpi, else the file's resolution tag, else 300 (72 dpi tags are defaults)."""
    tagged = page.xres * 25.4  # libvips keeps px per mm
    return float(dpi or (tagged if tagged > 100 else 300))


def render(data: Path, photo: Photo) -> pyvips.Image:
    """The photo as shown, full resolution, 8-bit sRGB: the render version when the render job
    has written one for the current settings (it is already rotated), else built from the master
    and the settings now (the master itself is never rotated or changed). Encode it with
    jpegsave/write_to_file and the wanted quality."""
    if photo.render_path:
        return pyvips.Image.new_from_file(str(data / photo.render_path))
    from immascan_api import restore  # restore builds on this module

    return restore.process(data, photo)


Rect = dict[str, float]  # cx, cy, w, h, angle: degrees clockwise on screen (y down), like CSS


def corners(r: Rect) -> NDArray[np.float32]:
    """The rect's corners, clockwise from the top left of the unrotated box."""
    t = np.deg2rad(r["angle"])
    rot = np.array([[np.cos(t), -np.sin(t)], [np.sin(t), np.cos(t)]])
    local = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]]) * [r["w"] / 2, r["h"] / 2]
    return np.asarray(local @ rot.T + [r["cx"], r["cy"]], np.float32)


def cut(page: pyvips.Image, r: Rect, dst: Path) -> None:
    """Write the rect's content, straightened, as a TIFF (the page's bit depth). One resample;
    tilts under 0.1° are not worth the sharpness and are only cropped."""
    w, h = max(1, round(r["w"])), max(1, round(r["h"]))
    quad = corners(r)
    inside = quad.min() >= 0 and (quad.max(0) <= [page.width, page.height]).all()
    if abs(r["angle"]) < 0.1 and inside:  # an off-page part goes through extend="copy" below
        x, y = round(r["cx"] - r["w"] / 2), round(r["cy"] - r["h"] / 2)
        x0, y0 = min(max(0, x), page.width - 1), min(max(0, y), page.height - 1)
        out = page.crop(x0, y0, min(w, page.width - x0), min(h, page.height - y0))
    else:
        x0, y0 = np.clip(np.floor(quad.min(0)) - 2, 0, [page.width - 1, page.height - 1]).astype(
            int
        )
        x1, y1 = np.clip(np.ceil(quad.max(0)) + 2, 1, [page.width, page.height]).astype(int)
        t = np.deg2rad(r["angle"])
        # vips maps input -> output: out = M (in + idx/idy) + odx/ody; M undoes the tilt
        out = page.crop(int(x0), int(y0), int(x1 - x0), int(y1 - y0)).affine(
            [np.cos(t), np.sin(t), -np.sin(t), np.cos(t)],
            interpolate=pyvips.Interpolate.new("bicubic"),
            idx=x0 - r["cx"], idy=y0 - r["cy"], odx=w / 2, ody=h / 2,
            oarea=[0, 0, w, h], extend="copy",
        )  # fmt: skip
    out = out.copy()
    out.remove("orientation")  # the master is upright in its own pixels; rotation lives in the DB
    # tiled: the render reads it with random access (rotation), which on a strip TIFF costs
    # a decoded copy of the whole photo in memory
    out.tiffsave(str(dst), compression="deflate", predictor="horizontal", tile=True)


# Memory: a print has ~10^6 points, so every whole-array temporary in here is 6-24 MB on a board
# with 320 (m34). Point lists are float32 and handled CHUNK by CHUNK, page-size floats by ROWS;
# neither changes a result.
CHUNK, ROWS = 1 << 16, 128
SPLIT_DPI = 200  # gutters are ~1 px lines at 300 dpi: too faint, and phase-dependent, at 100


def detect(rgb: NDArray[np.uint8], dpi: float, page: pyvips.Image | None = None) -> list[Rect]:
    """Rotated rectangles of the prints on a page preview, in preview px, top to bottom.
    A rect is the paper edge: white border and caption included. With the full `page`,
    touching prints are separated on a ~200 dpi copy of their region, else on the preview."""
    lab = np.empty(rgb.shape, np.float32)
    for i in range(0, len(rgb), ROWS):
        rows = rgb[i : i + ROWS].astype(np.float32) / 255
        lab[i : i + ROWS] = cv2.cvtColor(rows, cv2.COLOR_RGB2Lab)
    mask = _print_mask(lab, max(4, round(dpi / 12)))
    lum = lab[..., 0].copy()  # all that is needed from here on
    del lab
    count, labels = cv2.connectedComponents(mask)
    min_side = dpi  # nothing smaller than an inch is a print
    rects = []
    for i in range(1, count):
        pts = _points((labels == i).astype(np.uint8))
        if len(pts) < min_side * min_side:
            continue
        if page is None:
            parts = _split(pts, lum, min_side, 3)
        else:
            parts = _split_fine(pts, page, rgb.shape, dpi)
        for cut_part in parts:
            # a gutter cut leaves the neighbour's edge line on this side; prints are solid
            part = _solid(cut_part, 5)
            if len(part) < min_side * min_side:
                continue
            (_, _), (w, h), _ = cv2.minAreaRect(part)
            if len(part) >= 0.6 * w * h:
                rects.append(_fit(part))
    return sorted(rects, key=lambda r: (r["cy"], r["cx"]))


def _print_mask(lab: NDArray[np.float32], margin: int) -> NDArray[np.uint8]:
    """1 where the page shows a print, 0 on the lid."""
    raw = _background(lab, margin).astype(np.uint8)
    colour = cv2.morphologyEx(raw, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    # Edges (the print's thin grey edge, the paper/lid step) close the outline where the paper
    # is too close to the lid colour; everything inside the outline is print. That also fills
    # lid-coloured picture areas (white sky on a white lid, black on the dark sheet). Edge
    # pixels on the outer rim stay out, so the closing does not fatten the print.
    # shortcut: paper within ~2 ΔE of the lid and no visible edge still loses its border,
    # upgrade with a texture channel or a MobileSAM fallback if real pages show it.
    lum = cv2.GaussianBlur(lab[..., 0], (0, 0), 1.0)
    grad = np.hypot(cv2.Sobel(lum, cv2.CV_32F, 1, 0), cv2.Sobel(lum, cv2.CV_32F, 0, 1)) / 8
    edge = cv2.morphologyEx((grad > 0.6).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5)))
    edges, solid = edge.astype(bool), colour.astype(bool)
    filled = (solid | edges).astype(np.uint8)
    outlines, _ = cv2.findContours(filled, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(filled, outlines, -1, 1, -1)
    outside = cv2.dilate(1 - filled, np.ones((5, 5), np.uint8)).astype(bool)
    return np.asarray(filled.astype(bool) & ~(outside & edges & ~solid), np.uint8)


def _points(mask: NDArray[np.uint8]) -> NDArray[np.float32]:
    """The centres (x, y) of the mask's pixels, row by row."""
    found = cv2.findNonZero(mask)  # int32; np.argwhere needs four times the memory
    pts = np.empty((0, 2), np.float32) if found is None else found.reshape(-1, 2).astype(np.float32)
    return np.add(pts, np.float32(0.5), out=pts)


def _drawn(pts: NDArray[np.float32], x0: int, y0: int, w: int, h: int) -> NDArray[np.uint8]:
    """The mask of w x h px at (x0, y0) that has these points."""
    mask = np.zeros((h, w), np.uint8)
    for i in range(0, len(pts), CHUNK):
        xy = pts[i : i + CHUNK].astype(int) - [x0, y0]
        mask[xy[:, 1], xy[:, 0]] = 1
    return mask


def _split_fine(
    pts: NDArray[np.float32], page: pyvips.Image, shape: tuple[int, ...], dpi: float
) -> list[NDArray[np.float32]]:
    """`_split` on the region cut from the full page at ~SPLIT_DPI; parts in preview px."""
    s = max(page.width, page.height) / max(shape[:2])  # page px per preview px
    g = min(1.0, SPLIT_DPI / (dpi * s))  # fine px per page px
    x0, y0 = np.floor(pts.min(0)).astype(int)
    x1, y1 = np.ceil(pts.max(0)).astype(int)
    px0, py0 = int(x0 * s), int(y0 * s)
    pw, ph = (
        min(page.width, int(np.ceil(x1 * s))) - px0,
        min(page.height, int(np.ceil(y1 * s))) - py0,
    )
    region = page.crop(px0, py0, pw, ph)
    lum = (region.resize(g) if g < 1 else region).colourspace("lab")[0].numpy()
    mask = _drawn(pts, x0, y0, x1 - x0, y1 - y0)
    fine = cv2.resize(mask, (lum.shape[1], lum.shape[0]), interpolation=cv2.INTER_NEAREST)
    f = s * g  # fine px per preview px
    k = max(3, round(3 * dpi * f / 100))  # ~0.75 mm
    parts = _split(_points(np.asarray(fine, np.uint8)), lum, dpi * f, k)
    for p in parts:
        for i in range(0, len(p), CHUNK):
            p[i : i + CHUNK] = (p[i : i + CHUNK] / g + [px0, py0]) / s
    return parts


def _solid(pts: NDArray[np.float32], size: int) -> NDArray[np.float32]:
    """The points minus attached lines thinner than `size` px (a neighbour's edge line or shadow
    left behind by a gutter cut)."""
    x0, y0 = np.floor(pts.min(0)).astype(int)
    x1, y1 = np.floor(pts.max(0)).astype(int)
    m = _drawn(pts, x0, y0, x1 - x0 + 1, y1 - y0 + 1)
    solid = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((size, size), np.uint8))
    out = _points(np.asarray(solid, np.uint8))
    return np.add(out, np.array([x0, y0], np.float32), out=out)


def distance(img: NDArray[np.float32], colour: NDArray[Any]) -> NDArray[np.float32]:
    """How far each pixel is from `colour` (float32 too), in the image's colour space."""
    out = np.empty(img.shape[:2], np.float32)
    for i in range(0, len(img), ROWS):
        out[i : i + ROWS] = np.linalg.norm(img[i : i + ROWS] - colour, axis=2)
    return out


def _background(lab: NDArray[Any], margin: int) -> NDArray[np.bool_]:
    """Foreground mask. The lid is one of the two commonest colours of the page margin (prints
    often cover most of it, so the white paper border can outnumber the lid there); of the two,
    the lid is the one that leaves less foreground, since it surrounds every print."""
    strip = np.concatenate(
        [
            lab[:margin],
            lab[-margin:],
            lab[:, :margin].swapaxes(0, 1),
            lab[:, -margin:].swapaxes(0, 1),
        ],
        axis=1,
    ).reshape(-1, 3)
    bins, counts = np.unique(np.round(strip / 2), axis=0, return_counts=True)
    bins = bins[np.argsort(-counts)] * 2
    others = bins[np.linalg.norm(bins - bins[0], axis=1) > 4]
    # judged at one fixed threshold: a noisier candidate must not win by a laxer one
    lid = min([bins[0], *others[:1]], key=lambda c: int((distance(lab, c) > 3).sum()))
    near = strip[np.linalg.norm(strip - lid, axis=1) < 3]  # paper may sit ~5 ΔE away
    bg = np.median(near, axis=0).astype(np.float32)
    sigma = 1.4826 * np.median(np.linalg.norm(near - bg, axis=1))
    return np.asarray(distance(lab, bg) > max(3.0, 6 * sigma))


def _split(
    pts: NDArray[np.float32], lum: NDArray[Any], min_side: float, k: int
) -> list[NDArray[np.float32]]:
    """Cut a region of touching prints along straight gutters: a thin line, darker (edge
    shadow) or lighter (lid gap) than both sides, parallel to the region's sides, across at least
    70 % of it and reaching both ends. `k` is the line's half-width allowance in px."""
    (cx, cy), (w, h), angle = cv2.minAreaRect(pts)
    w, h = int(np.ceil(w)) + 2, int(np.ceil(h)) + 2
    m = cv2.getRotationMatrix2D((cx, cy), angle, 1.0)  # page -> region frame, axis-aligned
    m[:, 2] += np.array([w / 2 - cx, h / 2 - cy])

    def local() -> Iterator[NDArray[np.float64]]:  # the points in that frame
        for i in range(0, len(pts), CHUNK):
            yield np.asarray(pts[i : i + CHUNK] @ m[:, :2].T + m[:, 2], np.float64)

    patch = cv2.warpAffine(lum, m, (w, h), flags=cv2.INTER_LINEAR)
    inside = np.zeros((h, w), np.uint8)
    for part in local():
        xy = np.clip(np.round(part).astype(int), 0, [w - 1, h - 1])
        inside[xy[:, 1], xy[:, 0]] = 1
    best = (0.0, 0, 0)  # score, axis (0 = horizontal gutter), position
    for axis in (0, 1):
        img, ins = (patch, inside) if axis == 0 else (patch.T, inside.T)
        # long blur for the coverage (noise), short blur for the ends (the line's own extent)
        line, sharp = (_lines(np.ascontiguousarray(img), n, k) for n in (5 * k, 3))
        span = cv2.dilate(ins, np.ones((2 * k + 1, 1), np.uint8))[k:-k].astype(bool)
        frac = (line & span).sum(1) / np.maximum(span.sum(1), 1)
        for row in range(max(0, int(min_side) - k), len(frac) - int(min_side) + k):
            if frac[row] < 0.7 or frac[row] <= best[0]:
                continue
            run = sharp[row][span[row]]  # a gutter crosses the borders too; a crease does not
            if run[: 2 * k].mean() >= 0.5 and run[-2 * k :].mean() >= 0.5:  # mask may overshoot
                best = (float(frac[row]), axis, row + k)
    score, axis, pos = best
    if not score:
        return [pts]
    side = np.concatenate([part[:, 1 - axis] < pos for part in local()])
    halves = [_solid(half, 2 * k + 1) for half in (pts[side], pts[~side]) if len(half)]
    return [p for half in halves if len(half) for p in _split(half, lum, min_side, k)]


def _lines(img: NDArray[Any], blur: int, k: int) -> NDArray[np.bool_]:
    """Pixels on (or within k rows of) a horizontal thin line: darker or lighter by 3 L than
    the rows k above and below, after averaging `blur` px along the line."""
    b = cv2.blur(img, (blur, 1))
    up, mid, down = b[: -2 * k], b[k:-k], b[2 * k :]
    hit = ((np.minimum(up, down) - mid > 3) | (mid - np.maximum(up, down) > 3)).astype(np.uint8)
    # ±k rows of slack: the region frame and two touching prints are rarely exactly parallel
    return cv2.dilate(hit, np.ones((2 * k + 1, 1), np.uint8)).astype(bool)


def _fit(pts: NDArray[np.float32]) -> Rect:
    """minAreaRect, refined: the angle (within ±1°, 0.05° steps) minimises a trimmed bounding
    box, and each side sits at the median of the per-row extremes, so a dust speck, a shadow
    sliver or a ragged border neither tilts nor stretches nor shrinks it."""
    angle = cv2.minAreaRect(pts)[2]
    sample = pts[:: max(1, len(pts) // 50_000)]

    def frame(p: NDArray[np.float32], a: float) -> NDArray[np.float64]:
        t = np.deg2rad(a)
        return np.asarray(p @ np.array([[np.cos(t), -np.sin(t)], [np.sin(t), np.cos(t)]]))

    def area(a: float) -> float:
        lo, hi = np.quantile(frame(sample, a), [0.001, 0.999], axis=0)
        return float(np.prod(hi - lo))

    angle = min(np.arange(angle - 1, angle + 1.01, 0.05), key=area)
    angle = (angle + 45) % 90 - 45  # |angle| <= 45; w and h follow the rotated axes
    u = frame(pts, angle)
    lo, hi = np.empty(2), np.empty(2)
    for axis in (0, 1):
        rows = np.floor(u[:, 1 - axis]).astype(int)  # centres sit on .5: never round them
        rows -= rows.min()
        first = np.full(rows.max() + 1, np.inf)
        last = np.full(rows.max() + 1, -np.inf)
        np.minimum.at(first, rows, u[:, axis])
        np.maximum.at(last, rows, u[:, axis])
        seen = np.isfinite(first)
        lo[axis], hi[axis] = np.median(first[seen]) - 0.5, np.median(last[seen]) + 0.5  # edges
    t = np.deg2rad(angle)
    c = (lo + hi) / 2 @ np.array([[np.cos(t), np.sin(t)], [-np.sin(t), np.cos(t)]])
    w, h = hi - lo
    return {
        "cx": float(c[0]),
        "cy": float(c[1]),
        "w": float(w),
        "h": float(h),
        "angle": float(angle),
    }


def weights_file(name: str) -> Path | None:
    """A weights file kept out of the repo: in `IMMASCAN_WEIGHTS_DIR` when set (the image), else
    in the dev cache that scripts/dev_models.sh fills. None when absent."""
    folder = os.environ.get("IMMASCAN_WEIGHTS_DIR") or Path.home() / ".cache/immascan/models"
    return p if (p := Path(folder) / name).is_file() else None


YUNET = Path(__file__).parent / "weights" / "face_detection_yunet_2026may.onnx"
YUNET_SHA256 = "ebafce4e3c118d6554634be5c27ab333b4c047a9a8c3faf1d7cf93101c22f0f0"
YUNET_SCORE = 0.8
ORIENT_LONG_SIDE = 640
Faces = Callable[[NDArray[np.uint8]], list[float]]  # BGR image -> face confidences


def _yunet_file() -> bytes:
    if hashlib.sha256(data := YUNET.read_bytes()).hexdigest() != YUNET_SHA256:
        raise RuntimeError("yunet weights do not match their pinned sha256")
    return data


@cache
def _yunet() -> cv2.FaceDetectorYN:
    _yunet_file()
    return cv2.FaceDetectorYN.create(str(YUNET), "", (320, 320), score_threshold=YUNET_SCORE)


def yunet_rows(bgr: NDArray[np.uint8]) -> NDArray[np.float32]:
    """YuNet detections, one row each: x, y, w, h, five (x, y) landmarks, score (px)."""
    if lowmem.active():
        return _yunet_lean(bgr)
    detector = _yunet()
    detector.setInputSize((bgr.shape[1], bgr.shape[0]))
    _, faces = detector.detect(bgr)
    return np.empty((0, 15), np.float32) if faces is None else np.asarray(faces, np.float32)


def _yunet_lean(bgr: NDArray[np.uint8]) -> NDArray[np.float32]:
    """The rows of OpenCV's FaceDetectorYN with 42 MB instead of 77 at 1120 px, and nothing kept:
    the network in ONNX Runtime, and what OpenCV's postProcess does with its answers."""
    import onnxruntime as ort

    opts = lowmem.ort_options(1)
    opts.log_severity_level = 3
    net = ort.InferenceSession(_yunet_file(), opts, providers=["CPUExecutionProvider"])
    h, w = bgr.shape[:2]
    x = np.zeros((1, 3, -(-h // 32) * 32, -(-w // 32) * 32), np.float32)
    x[0, :, :h, :w] = bgr.transpose(2, 0, 1)
    outputs = [o.name for o in net.get_outputs()]
    out = dict(zip(outputs, net.run(None, {"input": x}), strict=True))
    found = []
    for step in (8, 16, 32):
        cls, obj, box, points = (out[f"{k}_{step}"][0] for k in ("cls", "obj", "bbox", "kps"))
        score = np.sqrt(cls[:, 0].clip(0, 1) * obj[:, 0].clip(0, 1))
        hit = np.flatnonzero(score >= YUNET_SCORE)
        cell = np.stack(np.divmod(hit, x.shape[3] // step)[::-1], axis=1)  # column, row
        size = np.exp(box[hit, 2:]) * step
        corner = (cell + box[hit, :2]) * step - size / 2
        marks = (points[hit].reshape(-1, 5, 2) + cell[:, None]) * step
        found.append(np.hstack([corner, size, marks.reshape(-1, 10), score[hit, None]]))
    rows = np.vstack(found).astype(np.float32)
    if len(rows) > 1:
        boxes = rows[:, :4].astype(int).tolist()
        keep = cv2.dnn.NMSBoxes(boxes, rows[:, 14].tolist(), YUNET_SCORE, 0.3)
        rows = rows[np.asarray(keep, np.intp)]
    return rows


def yunet_faces(bgr: NDArray[np.uint8]) -> list[float]:
    return [float(f[-1]) for f in yunet_rows(bgr)]


ORIENT_MODEL = "orientation-v1.onnx"  # ours, tools/orientation; models/orientation/MODEL_CARD.md
ORIENT_MODEL_SHA256 = "89991849c486286ae058c116bd169419bbca7acca78d997e7f71d1ba2bffc5af"
# below this top probability the classifier's answer is "unsure". 0.9, not the plan's 0.8: the
# model is short of its 95 % target (90 % held-out), and at 0.9 a confident wrong turn is ~0.5 %
# of photos (2.3 % at 0.8, single pass), for ~30 % unsure (reports/*_orientation-model)
ORIENT_SURE = 0.9
Classify = Callable[[NDArray[np.uint8]], NDArray[np.float32] | None]  # BGR -> P(0/90/180/270)


@cache
def _orient_session(path: Path) -> Any:
    """None when the file does not match its pin: orientation then falls back to faces only."""
    if hashlib.sha256(path.read_bytes()).hexdigest() != ORIENT_MODEL_SHA256:
        return None
    import onnxruntime as ort  # only when needed: ~40 MB the API process need not hold

    opts = lowmem.ort_options(2)  # Pi: leave cores to the rest
    return ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])


ORIENT_HEAD = "orientation-v2.npz"  # ours: a head on DINOv2-S tokens; models/orientation/
ORIENT_HEAD_SHA256 = "175ecb6c792cec63cac45b767a8420619916bed477730d66fdb5b1137880f788"


@cache
def _orient_head(path: Path) -> list[NDArray[np.float32]] | None:
    """The head's layers (w0, b0, w1, b1, ...); None when the file does not match its pin."""
    if hashlib.sha256(path.read_bytes()).hexdigest() != ORIENT_HEAD_SHA256:
        return None
    with np.load(path, allow_pickle=False) as z:
        return [z[f"{k}{i}"] for i in range(len(z.files) // 2) for k in "wb"]


def _probs_v2(bgr: NDArray[np.uint8]) -> NDArray[np.float32] | None:
    """orientation-v2: the head scores how upright each of the photo's 4 quarter turns looks, a
    softmax over them picks one. None without its head or the DINOv2 weights."""
    from immascan_api import embeddings  # here: embeddings imports this module

    path = weights_file(ORIENT_HEAD)
    if path is None or (layers := _orient_head(path)) is None:
        return None
    x = embeddings.prep(np.ascontiguousarray(bgr[..., ::-1]))
    # one batch of the 4 turns, as trained: the 8-bit backbone quantizes per batch
    if (tokens := embeddings.tokens(np.stack([np.rot90(x, j) for j in range(4)]))) is None:
        return None
    h = pool_tokens(tokens).reshape(4, -1)
    for i in range(0, len(layers), 2):
        h = h @ layers[i] + layers[i + 1]
        h = np.maximum(h, 0) if i + 2 < len(layers) else h
    e = np.exp(h[:, 0] - h[:, 0].max())
    # turn j (counter-clockwise) upright = turn the photo (4 - j) % 4 times clockwise
    return np.asarray(np.roll((e / e.sum())[::-1], 1), np.float32)


def _probs_v1(bgr: NDArray[np.uint8]) -> NDArray[np.float32] | None:
    """orientation-v1, averaged over the photo's 4 quarter turns (+1.5 points held-out, confident
    errors more than halved). None without its weights."""
    path = weights_file(ORIENT_MODEL)
    if path is None or (session := _orient_session(path)) is None:
        return None
    rgb = cv2.resize(bgr, (224, 224), interpolation=cv2.INTER_AREA)[..., ::-1]
    turns = np.stack([np.rot90(rgb, j) for j in range(4)])  # j more turns: class k reads k + j
    p = np.asarray(session.run(None, {"image": turns})[0], np.float32)
    return np.mean([np.roll(p[j], -j) for j in range(4)], axis=0, dtype=np.float32)


def v2_ready() -> bool:
    """orientation-v2 can run: its head and the DINOv2 weights are there and match their pins.
    Hashes each file once per process; loads no model."""
    from immascan_api import embeddings  # here: embeddings imports this module

    path = weights_file(ORIENT_HEAD)
    return path is not None and _orient_head(path) is not None and embeddings.available()


def orientation_probs(
    bgr: NDArray[np.uint8], model: str | None = None
) -> NDArray[np.float32] | None:
    """The classifier's probability for each rotation (index k = turn 90k° clockwise to show it
    upright), None without weights. orientation-v1 unless `model` (default: IMMASCAN_ORIENTATION)
    is v2 and its head and the DINOv2 weights are there: v2 is 3-4 points better but ~30x slower
    on the CPU (reports/*_orientation-v2; `orientation.py` picks one). Input: BGR, any size."""
    if (model or Settings.from_env().orientation) == "v2" and (p := _probs_v2(bgr)) is not None:
        return p
    return _probs_v1(bgr)


def _timed(
    small: NDArray[np.uint8], name: str, detail: dict[str, Any]
) -> NDArray[np.float32] | None:
    """One model's scores per turn (`v1_0` .. `v1_270`, None without its files) and its time, for
    the debug log. A model that raises gives None and `{name}_error`: the log never fails a cut."""
    start = time.perf_counter()
    try:
        probs = (_probs_v2 if name == "v2" else _probs_v1)(small)
    except Exception:
        log.warning("orientation %s failed (debug log)", name, exc_info=True)
        probs, detail[f"{name}_error"] = None, "model_failed"
    detail[f"{name}_ms"] = None if probs is None else round(1000 * (time.perf_counter() - start), 1)
    for k in range(4):
        detail[f"{name}_{90 * k}"] = None if probs is None else round(float(probs[k]), 4)
    return probs


def pool_tokens(tokens: NDArray[np.float32]) -> NDArray[np.float32]:
    """orientation-v2's input from DINOv2 tokens (N x 261 x C): CLS and the 16 x 16 patches
    averaged to a 4 x 4 grid, N x 17 x C. The grid keeps where things are (sky above, ground
    below), which a pooled vector loses."""
    n, c = tokens.shape[0], tokens.shape[2]
    grid = tokens[:, 5:].reshape(n, 4, 4, 4, 4, c).mean((2, 4)).reshape(n, 16, c)
    return np.concatenate([tokens[:, :1], grid], axis=1)


def _orient_input(bgr: NDArray[np.uint8]) -> NDArray[np.uint8]:
    scale = ORIENT_LONG_SIDE / max(bgr.shape[:2])
    return np.ascontiguousarray(
        cv2.resize(bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), np.uint8
    )


def score_rest(bgr: NDArray[np.uint8], detail: dict[str, Any]) -> dict[str, Any]:
    """The debug log's scores of the models `orient` did not run on this photo."""
    small = _orient_input(bgr)
    for name in ("v1", "v2"):
        if f"{name}_0" not in detail:
            _timed(small, name, detail)
    return detail


def orient(
    bgr: NDArray[np.uint8],
    faces: Faces = yunet_faces,
    classify: Classify | None = None,
    model: str | None = None,
    detail: dict[str, Any] | None = None,
) -> tuple[int, bool]:
    """(rotation clockwise to show the photo upright, unsure). Run on the cut, which is already
    deskewed. Clear faces decide: vote over the 4 rotations by the summed face confidence (the
    face count matters more than size, since YuNet still fires on one large upside-down face).
    Otherwise the classifier decides; unsure when it is below ORIENT_SURE, or confident and at
    odds with the faces. Without faces or the classifier: rotation 0, unsure. `model`: v1 or v2
    (`orientation.decide`). `detail` (the debug log, `orientation_debug`) gets what each part
    saw; both models then score the photo, the one in use decides."""
    small = _orient_input(bgr)
    found = {
        (360 - 90 * k) % 360: faces(np.ascontiguousarray(np.rot90(small, k))) for k in range(4)
    }
    scores = {r: sum(f) for r, f in found.items()}
    best, second = sorted(scores.values(), reverse=True)[:2]
    rotation = max(scores, key=scores.__getitem__) if best else 0
    faces_unsure = best < 1.5 * second or best == 0
    if detail is None or classify:
        probs = classify(small) if classify else orientation_probs(small, model)
    else:
        for r in found:
            detail[f"faces_{r}"], detail[f"face_score_{r}"] = len(found[r]), round(scores[r], 3)
        detail |= {"face_turn": rotation if best else None, "faces_unsure": faces_unsure}
        # the model in use only (v1 when v2 gives nothing, as orientation_probs): the other one is
        # scored after the cut's commit (score_rest), so its time holds no write lock
        probs = _timed(small, "v2", detail) if model == "v2" else None
        if probs is None:
            probs = _timed(small, "v1", detail)
    if probs is None:
        return rotation, faces_unsure
    guess, sure = 90 * int(probs.argmax()), float(probs.max()) >= ORIENT_SURE
    if faces_unsure:
        return guess, not sure
    return rotation, sure and guess != rotation
