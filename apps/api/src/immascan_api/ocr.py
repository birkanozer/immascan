"""Text printed on a print's border (m30): a photo lab's date ("JUN 74", "12.08.1983") or a
place, read with PP-OCR (detection + recognition, ONNX) from the four outer bands of the master
and offered in Review as a hint the user applies or dismisses; never written without them.

Numbers behind the settings: plans/archive/20261217_1143_m30-ocr-dates/spike.md."""

import calendar
import hashlib
import re
import time
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pyvips
from fastapi import APIRouter, Depends
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from immascan_api import imaging, jobs, lowmem, ocr_debug
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine
from immascan_api.models import Job, JobStatus, Photo, Setting

# PP-OCRv3 English detection and recognition (Apache-2.0, PaddleOCR), RapidOCR's ONNX export;
# weights/SOURCES.md
DET, DET_SHA256 = (
    "en_PP-OCRv3_det_infer.onnx",
    "f139598bc2af4e4b6fe98dec11574e30edfdd91fc94ac1425c18ace3bd5a866b",
)
REC, REC_SHA256 = (
    "en_PP-OCRv3_rec_infer.onnx",
    "ef7abd8bd3629ae57ea2c28b425c1bd258a871b93fd2fe7c433946ade9b5d9ea",
)
LONG_SIDE = 1600  # the master is read at this size: border text is then ~15-35 px high
BAND = 0.15  # each outer band, as a share of the short side (borders are 3-9 %, more at the foot)
MIN_CONF = 0.85  # a line below this mean character confidence is not used
REC_HEIGHT = 48
REC_BATCH = 16
MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)

Line = tuple[str, float, bool]  # text, confidence, lies on the paper border


@cache
def _pinned(path: Path, sha: str) -> bool:
    return hashlib.sha256(path.read_bytes()).hexdigest() == sha


def available() -> bool:
    """Both weights files are there and match their pins (else no hints, quietly)."""
    for name, sha in ((DET, DET_SHA256), (REC, REC_SHA256)):
        path = imaging.weights_file(name)
        if path is None or not _pinned(path, sha):
            return False
    return True


@cache
def _sessions(det: Path, rec: Path) -> tuple[Any, Any, list[str]]:
    import onnxruntime as ort  # only in the worker that reads text

    opts = lowmem.ort_options(2)  # Pi: leave cores to the rest
    # every band has its own shape: the arena would keep ~100 MB more for ~15 % speed
    opts.enable_cpu_mem_arena = opts.enable_mem_pattern = False
    d, r = (
        ort.InferenceSession(str(p), opts, providers=["CPUExecutionProvider"]) for p in (det, rec)
    )
    chars = r.get_modelmeta().custom_metadata_map["character"].split("\n")
    return d, r, ["", *chars, " "]  # CTC blank first, space last


def _detect(det: Any, bgr: NDArray[np.uint8]) -> list[NDArray[np.float32]]:
    """Text boxes (4 corner points each) by DB post-processing of the probability map."""
    h, w = bgr.shape[:2]
    pad = np.zeros(((h + 31) // 32 * 32, (w + 31) // 32 * 32, 3), np.uint8)
    pad[:h, :w] = bgr
    x = ((pad / np.float32(255) - MEAN) / STD).transpose(2, 0, 1)[None].astype(np.float32)
    prob = det.run(None, {det.get_inputs()[0].name: x})[0][0, 0][:h, :w]
    contours, _ = cv2.findContours(
        (prob > 0.3).astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE
    )
    boxes: list[NDArray[np.float32]] = []
    for c in contours:
        (cx, cy), (bw, bh), angle = cv2.minAreaRect(c)
        if min(bw, bh) < 3:
            continue
        mask = np.zeros(prob.shape, np.uint8)
        cv2.drawContours(mask, [c], -1, 1, -1)
        if prob[mask > 0].mean() < 0.5:
            continue
        grow = bw * bh * 1.6 / (2 * (bw + bh))  # DB's unclip, as a plain grow of the rectangle
        rect = ((cx, cy), (bw + 2 * grow, bh + 2 * grow), angle)
        boxes.append(np.asarray(cv2.boxPoints(rect), np.float32))
    return boxes


def _crop(bgr: NDArray[np.uint8], pts: NDArray[np.float32]) -> NDArray[np.uint8]:
    s, d = pts.sum(1), np.diff(pts, axis=1)[:, 0]
    tl, tr, br, bl = pts[s.argmin()], pts[d.argmin()], pts[s.argmax()], pts[d.argmax()]
    w = int(max(np.linalg.norm(tl - tr), np.linalg.norm(bl - br)))
    h = int(max(np.linalg.norm(tl - bl), np.linalg.norm(tr - br)))
    m = cv2.getPerspectiveTransform(
        np.array([tl, tr, br, bl], np.float32),
        np.array([[0, 0], [w, 0], [w, h], [0, h]], np.float32),
    )
    out = cv2.warpPerspective(
        bgr, m, (max(w, 1), max(h, 1)), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
    )
    return np.asarray(np.rot90(out) if h > 1.5 * w else out, np.uint8)


def _recognise(
    rec: Any, chars: list[str], crops: list[NDArray[np.uint8]]
) -> list[tuple[str, float]]:
    """Greedy CTC read of each crop: text and mean confidence of its characters. At most
    REC_BATCH crops per run, so a busy band cannot build one huge tensor (Pi memory)."""
    if len(crops) > REC_BATCH:
        return [
            r
            for i in range(0, len(crops), REC_BATCH)
            for r in _recognise(rec, chars, crops[i : i + REC_BATCH])
        ]
    if not crops:
        return []
    widths = [min(960, max(1, round(REC_HEIGHT * c.shape[1] / c.shape[0]))) for c in crops]
    batch = np.zeros((len(crops), 3, REC_HEIGHT, max(*widths, REC_HEIGHT)), np.float32)
    for i, (c, w) in enumerate(zip(crops, widths, strict=True)):
        r = cv2.resize(c, (w, REC_HEIGHT)) / np.float32(255)
        batch[i, :, :, :w] = ((r - 0.5) / 0.5).transpose(2, 0, 1)
    out = []
    for p in rec.run(None, {rec.get_inputs()[0].name: batch})[0]:
        idx, conf = p.argmax(1), p.max(1)
        keep = (idx != 0) & np.r_[True, idx[1:] != idx[:-1]]
        text = "".join(chars[i] for i in idx[keep]).strip()
        out.append((text, float(conf[keep].mean()) if keep.any() else 0.0))
    return out


def _border(band: NDArray[np.uint8]) -> int:
    """Depth (rows from the outer edge, row 0) of the plain paper border: rows that are mostly
    the paper's colour, which is sampled just inside the edge. 0 for a borderless print."""
    h = int(band.shape[0])
    grey = cv2.blur(cv2.cvtColor(band, cv2.COLOR_BGR2GRAY), (3, 3)).astype(np.int16)
    w = grey.shape[1]
    grey = grey[:, w // 10 : w - w // 10]  # corners belong to the other bands too
    start = max(1, h // 25)  # past a sliver of scanner lid left by the cut
    paper = int(np.median(grey[start : start + max(2, h // 12)]))
    plain = (np.abs(grey - paper) <= 30).mean(axis=1) >= 0.6
    # shortcut: light paper only (a dark sky must not pass as border), so text on a black border
    # is never offered; detect the border by its edge instead if such prints turn up
    if paper < 150 or not plain[start]:
        return 0
    picture = np.convolve(~plain[start:], np.ones(3), "valid") == 3  # three rows not paper
    return start + int(np.argmax(picture)) if picture.any() else h


SIDES = ("top", "bottom", "left", "right")  # of the master as cut, before the user's turn


def read(bgr: NDArray[np.uint8], sides: list[str] | None = None) -> list[Line]:
    """Text lines on the four outer bands of a print (BGR, ~LONG_SIDE px). Each band is turned
    so its outer edge is on top; each line is read both ways up and kept the likelier way.
    `sides` (the debug log) gets each line's band, from SIDES."""
    det, rec, chars = _sessions(imaging.weights_file(DET), imaging.weights_file(REC))
    h, w = bgr.shape[:2]
    b = int(min(h, w) * BAND)
    lines: list[Line] = []
    for side, band in zip(
        SIDES,
        (
            bgr[:b],
            np.rot90(bgr[h - b :], 2),
            np.rot90(bgr[:, :b], 3),
            np.rot90(bgr[:, w - b :], 1),
        ),
        strict=True,
    ):
        band = np.ascontiguousarray(band)
        if not (border := _border(band)):
            continue  # no paper border on this side: nothing here may become a hint
        boxes = [p for p in _detect(det, band) if np.ptp(p[:, 0]) >= 6 and np.ptp(p[:, 1]) >= 6]
        crops = [_crop(band, p) for p in boxes]
        reads = _recognise(
            rec, chars, crops + [np.ascontiguousarray(np.rot90(c, 2)) for c in crops]
        )
        n = len(crops)
        # det splits a widely spaced "NIS  2000" in two: boxes at one height are one line
        groups: list[list[int]] = []
        for i in sorted(range(n), key=lambda i: boxes[i][:, 1].mean()):
            if groups:
                last = boxes[groups[-1][-1]]
                tall = max(np.ptp(last[:, 1]), np.ptp(boxes[i][:, 1]))
                if abs(boxes[i][:, 1].mean() - last[:, 1].mean()) < 0.5 * tall:
                    groups[-1].append(i)
                    continue
            groups.append([i])
        for g in groups:
            g.sort(key=lambda i: boxes[i][:, 0].mean())
            up, down = [reads[i] for i in g], [reads[n + i] for i in reversed(g)]
            best = [r for r in max(up, down, key=lambda rs: sum(c for _, c in rs)) if r[0]]
            if best:
                # on the paper: the line ends inside the border, not in the picture (a sign)
                paper = bool(max(boxes[i][:, 1].max() for i in g) <= border + 3)
                lines.append((" ".join(t for t, _ in best), min(c for _, c in best), paper))
                if sides is not None:
                    sides.append(side)
    return lines


# --- dates ------------------------------------------------------------------------------------

_MONTHS: dict[str, int] = {"SEPT": 9}
for _names in (
    "JANUARY FEBRUARY MARCH APRIL MAY JUNE JULY AUGUST SEPTEMBER OCTOBER NOVEMBER DECEMBER",
    "OCAK SUBAT MART NISAN MAYIS HAZIRAN TEMMUZ AGUSTOS EYLUL EKIM KASIM ARALIK",
):
    for _i, _n in enumerate(_names.split()):
        _MONTHS[_n] = _MONTHS[_n[:3]] = _i + 1
_MON = "|".join(sorted(_MONTHS, key=len, reverse=True))
# Turkish letters, and what the English model reads them as (Ş -> $), become ASCII
_FOLD = str.maketrans("ŞĞİÜÖÇ$•·*_,:", "SGIUOCS      ")
_LOOKALIKE = str.maketrans("OIL|", "0111")
_RANK = ("month", "exact")


def _numberish(m: re.Match[str]) -> str:
    """A token of digits and look-alike letters (1O.O8) is a number; other tokens stay."""
    t = m.group(0)
    if set(t) <= set("0123456789OIL|") and sum(c.isdigit() for c in t) * 2 >= len(t):
        return t.translate(_LOOKALIKE)
    return t


def _year(s: str) -> int | None:
    y = int(s)
    if len(s) == 2:
        y += 1900 if y >= 30 else 2000  # as lib/dates.ts reads two-digit decades
    return y if 1900 <= y <= date.today().year else None


def _exact(y: str, m: int | str, d: str) -> dict[str, Any] | None:
    year = _year(y)
    try:
        day = date(year, int(m), int(d)).isoformat() if year else None
    except ValueError:
        return None
    return {"kind": "exact", "from": day, "to": day, "text": day} if day else None


def _month(y: str, m: int) -> dict[str, Any] | None:
    year = _year(y)
    if year is None:
        return None
    last = calendar.monthrange(year, m)[1]
    text = f"{year}-{m:02d}"
    return {"kind": "month", "from": f"{text}-01", "to": f"{text}-{last}", "text": text}


def parse(line: str) -> dict[str, Any] | None:
    """A printed date as the API's date fields (`text` is a form the web date field reads back),
    or None: a month or a day, never a year alone. Numbers are day first; US order only when day
    first is impossible (08/25/83)."""
    t = re.sub(r"[0-9A-Z|]+", _numberish, line.upper().translate(_FOLD))
    t = re.sub(r"(?<=[A-Z])0(?=[A-Z])", "O", t)  # OCT0BER
    t = re.sub(r"\s+", " ", t).strip()
    if r := re.search(r"(?<!\d)(\d{4}) ?[./-] ?(\d{1,2}) ?[./-] ?(\d{1,2})(?!\d)", t):
        return _exact(r[1], r[2], r[3])
    if r := re.search(r"(?<!\d)(\d{1,2}) ?([./-]) ?(\d{1,2}) ?\2 ?(\d{4}|\d{2})(?!\d)", t):
        return _exact(r[4], r[3], r[1]) or _exact(r[4], r[1], r[3])
    if r := re.search(rf"\b({_MON})\.? ?(\d{{1,2}})(?: ?(\d{{4}})| (\d{{2}}))(?!\d)", t):
        return _exact(r[3] or r[4], _MONTHS[r[1]], r[2])
    if r := re.search(rf"(?<!\d)(\d{{1,2}}) ({_MON})\.? '?(\d{{4}}|\d{{2}})(?!\d)", t):
        return _exact(r[3], _MONTHS[r[2]], r[1])
    # a month and two digits up to 31 may be a day ("DEC 25", "DEC 31"); more digits after it:
    # a day, then a year
    if r := re.search(rf"\b({_MON})[.\- ']*(\d{{4}}|3[2-9]|[4-9]\d)(?! ?\d)", t):
        return _month(r[2], _MONTHS[r[1]])
    return None  # a bare four-digit number may be a lab's order number as well as a year


def _agree(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """One range lies inside the other (1974 and June 1974 agree)."""
    return bool(a["from"] <= b["from"] and b["to"] <= a["to"]) or bool(
        b["from"] <= a["from"] and a["to"] <= b["to"]
    )


def hint(lines: list[Line]) -> tuple[dict[str, Any], str] | None:
    """The one date hint of a print and the line it came from: confident lines on the paper only;
    a four-digit year overrules a two-digit reading it contradicts ("AGU1955" over a cut "AGU19");
    readings that still contradict give no hint."""
    found = [(d, t) for t, conf, paper in lines if conf >= MIN_CONF and paper and (d := parse(t))]
    if any(re.search(r"\d{4}", t) for _, t in found):
        sure = [d for d, t in found if re.search(r"\d{4}", t)]
        found = [
            (d, t) for d, t in found if re.search(r"\d{4}", t) or all(_agree(d, s) for s in sure)
        ]
    if not found or not all(_agree(a, b) for a, _ in found for b, _ in found):
        return None
    return max(found, key=lambda f: _RANK.index(f[0]["kind"]))


def printed(lines: list[Line]) -> dict[str, Any] | None:
    """What a photo stores: the confident paper lines, the date hint and its line; None when
    nothing was read."""
    # once each: the same text read on two borders is one line
    kept = list(dict.fromkeys(t for t, conf, paper in lines if conf >= MIN_CONF and paper))
    if not kept:
        return None
    found = hint(lines)
    return {"lines": kept, "date": found and found[0], "date_line": found and found[1]}


def small_bgr(path: Path) -> NDArray[np.uint8]:
    """The master at LONG_SIDE (8-bit sRGB, BGR order); never decoded at full size."""
    img = pyvips.Image.thumbnail(str(path), LONG_SIDE, size="down", no_rotate=True)
    img = img.colourspace("srgb")
    if img.hasalpha():
        img = img.flatten()
    rgb = img.cast("uchar").numpy()
    return np.ascontiguousarray(
        rgb[..., 2::-1] if rgb.ndim == 3 else np.repeat(rgb[..., None], 3, 2)
    )


def photo_ocr(payload: dict[str, Any]) -> None:
    """Job: read the border text of one photo's master and store it with its date hint. A photo
    cut again meanwhile (new master) is left to the job its cut queued. Ends `printed_pending`."""
    data = Settings.from_env().data
    engine = make_engine(data / "immascan.db")
    try:
        with Session(engine) as s:
            if (photo := s.get(Photo, payload["photo_id"])) is None or not photo.master_path:
                return
            if photo.original:  # a camera's file has no paper border
                return
            photo_id, rect, master = photo.id, dict(photo.rect), data / photo.master_path
            start, sides = time.perf_counter(), list[str]()
            try:
                # weights removed since the cut: no hint, but the photo must stop waiting for one
                lines = read(small_bgr(master), sides) if available() else None
                result = printed(lines) if lines is not None else None
            except Exception as e:
                s.expire_all()
                gone = s.get(Photo, photo_id) is None
                _log(s, photo_id, start, None, sides, type(e).__name__, gone)
                if gone:
                    return  # deleted while it was read (a delete does not wait for a hint)
                raise
            s.expire_all()
            photo = s.get(Photo, photo_id)
            if photo is not None and photo.rect == rect:
                photo.printed, photo.printed_pending = result, False
                s.commit()
            if photo is None or photo.rect == rect:  # a re-cut's own read logs the new master
                error = None if lines is not None else "no_weights"
                _log(s, photo_id, start, lines, sides, error, photo is None)
    finally:
        engine.dispose()


def _log(
    s: Session,
    photo_id: str,
    start: float,
    lines: list[Line] | None,
    sides: list[str],
    error: str | None,
    gone: bool,
) -> None:
    """Settings > Debug: one `ocr_log` row for this read; `error` a code or an exception's class
    name, never its message (it may carry the master's path); `gone`: the photo was deleted
    while it was read."""
    lines = lines or []
    found = hint(lines)
    d, used = found or (None, None)
    # the line the hint came from: its confidence and side
    i = next((i for i, (t, c, p) in enumerate(lines) if t == used and c >= MIN_CONF and p), None)
    ocr_debug.record(
        s,
        photo_id,
        "deleted" if gone else "failed" if error else "pending" if d else "no_text",
        {
            "det_model": DET,
            "rec_model": REC,
            "ms": round((time.perf_counter() - start) * 1000),
            "error": error,
            "lines": [
                {"text": t, "confidence": round(c, 3), "on_border": p, "master_side": side}
                for (t, c, p), side in zip(lines, sides, strict=False)
            ],
            "date_line": used,
            "confidence": None if i is None else round(lines[i][1], 3),
            "master_side": None if i is None else sides[i],
            "date_from": d and d["from"],
            "date_to": d and d["to"],
            "precision": d and d["kind"],
        },
    )


def _failed(s: Session, payload: dict[str, Any]) -> None:
    """A read that failed (or whose worker crashed) ends the wait, else Review polls for good;
    unless a newer cut has queued another read of the photo."""
    photo = s.get(Photo, payload.get("photo_id"))
    other = select(Job.id).where(
        Job.kind == "photo_ocr",
        Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
        Job.payload["photo_id"].as_string() == payload.get("photo_id"),
    )
    if photo is not None and s.scalar(other) is None:
        photo.printed_pending = False


SETTING = "ocr_enabled"


def enabled(s: Session) -> bool:
    """The user's switch; without one on, but off in low-memory mode (the det + rec sessions and
    a read need ~90 MB). shortcut: with a worker container, the mode of the process that asks
    (the API for Settings, the worker for cuts); upgrade if they differ in practice."""
    row = s.get(Setting, SETTING)
    return bool(row.value) if row is not None else not lowmem.active()


def enqueue(s: Session, photo: Photo) -> None:
    """A new master: drop the old text and, when this install has the weights and reading is
    on, read it again."""
    photo.printed, photo.printed_pending = None, available() and enabled(s)
    if photo.printed_pending:
        jobs.enqueue_once(s, "photo_ocr", photo.id)


settings_router = APIRouter(
    prefix="/api/settings/ocr", tags=["ocr"], dependencies=[Depends(require_session)]
)


class EnabledIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


@settings_router.get("")
def get_ocr(db: Db) -> EnabledIn:
    return EnabledIn(enabled=enabled(db))


@settings_router.put("")
def put_ocr(body: EnabledIn, db: Db) -> EnabledIn:
    """Read printed dates off the borders of new cuts (photos cut before keep theirs)."""
    db.merge(Setting(key=SETTING, value=body.enabled))
    db.commit()
    return body


jobs.HANDLERS |= {"photo_ocr": photo_ocr}
jobs.ON_FAIL |= {"photo_ocr": _failed}
