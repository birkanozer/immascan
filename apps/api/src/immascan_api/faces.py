"""Faces on photos (FR-30, FR-34): detection on the oriented photo, one 112 px sample per box,
embeddings. Face data is biometric (05-compliance): it stays on this machine, and vectors, crops
and names never reach logs, job payloads, error codes or URLs."""

import hashlib
import math
import time
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Annotated, Any, Literal

import cv2
import numpy as np
import pyvips
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import imaging, jobs, lowmem, photo_meta, restore, runners
from immascan_api.auth import require_session, room, with_room
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine
from immascan_api.models import (
    FaceEmbedding,
    FaceSample,
    Job,
    JobStatus,
    Model,
    Person,
    Photo,
    PhotoFace,
    Setting,
    Video,
)
from immascan_api.outbound import Device

SFACE_FILE = "face_recognition_sface_2021dec.onnx"  # not in the repo: image build / dev_models.sh
SFACE_SHA256 = "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"
SFACE_THRESHOLD = 0.363  # SFace's published cosine threshold
DEFAULT_THRESHOLD = 0.4  # for a model that reports none
LIKELY_MARGIN = 0.15  # a match this far above the threshold is "likely"
STAGE_THRESHOLDS = (13, 26)  # first age of youth and of adulthood; the setting `stage_thresholds`
SFACE_ID = "sface-2021dec"  # the built-in embedder; the `embedder` setting names the active one
CROP = 112
DETECT_LONG_SIDE = 1600  # detect on a thumbnail, cut the 112 px crops from full resolution
# ... in low-memory mode (YuNet takes ~150 MB at 1600, half at this): the smallest box kept
# (MIN_BOX) is still 22 px, and YuNet finds faces from ~10 px
DETECT_LEAN_SIDE = 1120
ORIGINAL_LONG_SIDE = 4096  # the crops of a disc photo are cut from its file at this size or more
# ... in low-memory mode: a 24 MP JPEG is then decoded at half size, not whole (124 MB)
ORIGINAL_LEAN_SIDE = 3000
SAME_FACE_IOU = 0.3  # a detection overlapping a stored box this much is that box
MANUAL_LONG_SIDE = 640  # px YuNet looks at inside a drawn box
MIN_BOX = 0.02  # normalised: smaller than 2 % of the photo is not a face worth a sample
Stage = Literal["childhood", "youth", "adulthood", "unknown"]
Rows = Callable[[np.ndarray[Any, Any]], np.ndarray[Any, Any]]  # BGR image -> YuNet rows


class EmbedError(Exception):
    """The embedder could not produce a vector; the message is a snake_case code."""


# --- geometry ---------------------------------------------------------------------------------

Num = Annotated[float, Field(allow_inf_nan=False, ge=0, le=1)]


class Box(BaseModel):
    """Normalised x, y, w, h on the oriented photo."""

    model_config = ConfigDict(extra="forbid")
    x: Num
    y: Num
    w: Annotated[float, Field(allow_inf_nan=False, ge=MIN_BOX, le=1)]
    h: Annotated[float, Field(allow_inf_nan=False, ge=MIN_BOX, le=1)]

    @model_validator(mode="after")
    def inside(self) -> Box:
        if self.x + self.w > 1 + 1e-6 or self.y + self.h > 1 + 1e-6:
            raise ValueError("box_out_of_bounds")
        return self


def box_iou(a: dict[str, float], b: dict[str, float]) -> float:
    w = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
    h = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
    inter = max(0.0, w) * max(0.0, h)
    return inter / (a["w"] * a["h"] + b["w"] * b["h"] - inter)


def rotate_box(box: dict[str, float], degrees: int) -> dict[str, float]:
    """The box after the photo is turned `degrees` (multiple of 90) clockwise."""
    x, y, w, h = box["x"], box["y"], box["w"], box["h"]
    for _ in range((degrees // 90) % 4):
        x, y, w, h = 1 - (y + h), x, h, w
    # float rounding can leave an edge box a hair outside the photo, which Box refuses
    return {"x": min(max(x, 0.0), 1 - w), "y": min(max(y, 0.0), 1 - h), "w": w, "h": h}


# --- images -----------------------------------------------------------------------------------


# The ArcFace/SFace 112 px template: left eye, right eye, nose, left and right mouth corner.
TEMPLATE = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    np.float32,
)


def sface_path() -> Path | None:
    """Where the SFace weights are: `IMMASCAN_WEIGHTS_DIR` (the image), else the dev cache that
    scripts/dev_models.sh fills. None when absent: boxes are still found, vectors are not made."""
    return imaging.weights_file(SFACE_FILE)


@cache
def _load_sface(path: Path) -> Callable[[np.ndarray[Any, Any]], Any]:
    """112 px BGR crop -> raw vector."""
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != SFACE_SHA256:
            raise EmbedError("model_unavailable")  # a tampered file is as good as a missing one
    if not lowmem.active():
        return cv2.FaceRecognizerSF.create(str(path), "").feature
    # Low-memory mode (m34): OpenCV takes ~120 MB to load SFace. ONNX Runtime gives the same vector
    # with 60, or with 7 from the split weights of the image (test_faces compares them).
    import onnxruntime as ort

    opts = lowmem.ort_options(1)
    opts.log_severity_level = 3  # the file lists its weights as inputs: a warning for each
    split = path.with_suffix(".split.onnx")
    path = split if split.is_file() else path
    session = ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
    name = session.get_inputs()[0].name

    def feature(crop: np.ndarray[Any, Any]) -> Any:
        rgb = crop[..., ::-1].transpose(2, 0, 1)[None].astype(np.float32)  # as feature() does
        return session.run(None, {name: rgb})[0]

    return feature


def split_sface(path: Path) -> None:
    """At the image build: write the model once more, with its weights in a file of their own next
    to it. ONNX Runtime maps such a file, where it copies the weights out of the model twice."""
    import onnxruntime as ort

    opts = lowmem.ort_options(1)
    opts.log_severity_level = 3
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC  # for any CPU
    opts.optimized_model_filepath = str(path.with_suffix(".split.onnx"))
    key = "session.optimized_model_external_initializers_"
    opts.add_session_config_entry(key + "file_name", path.with_suffix(".split.bin").name)
    opts.add_session_config_entry(key + "min_size_in_bytes", "1024")
    ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])


def _sface() -> Callable[[np.ndarray[Any, Any]], Any]:
    if (path := sface_path()) is None:
        raise EmbedError("model_unavailable")
    return _load_sface(path)


def oriented(data: Path, photo: Photo) -> pyvips.Image:
    """The photo as shown (rotation applied), 8-bit sRGB with three bands. The file of an
    untouched disc photo is not decoded finer than ORIGINAL_LONG_SIDE needs."""
    if restore.untouched(photo):
        side = ORIGINAL_LEAN_SIDE if lowmem.active() else ORIGINAL_LONG_SIDE
        img = imaging.open_master(data / photo.master_path, access="random", long_side=side)
        return img.rot(f"d{photo.rotation}") if photo.rotation else img
    return imaging.render(data, photo)  # render.jpg or restore.process: always 3-band uchar


def _in_request(data: Path, photo: Photo) -> pyvips.Image:
    """`oriented` for a box the user draws. A request never decodes an original (a progressive one
    is held whole at any size): a disc photo without a render is cut from its preview.
    shortcut: a face under ~7 % of the photo's long side is enlarged for its vector; re-cut it in a
    job if small hand-drawn faces are matched badly."""
    if photo.original and not photo.render_path:
        img = pyvips.Image.new_from_file(str(data / "photos" / photo.id / "preview.jpg"))
        return img.rot(f"d{photo.rotation}") if photo.rotation else img
    return oriented(data, photo)


def _bgr(img: pyvips.Image) -> np.ndarray[Any, Any]:
    return np.ascontiguousarray(img.numpy()[..., ::-1])


def _region(
    img: pyvips.Image, x: float, y: float, w: float, h: float, margin: float
) -> tuple[np.ndarray[Any, Any], int, int]:
    """BGR pixels around a box (px) plus the region's origin."""
    x0, y0 = max(0, math.floor(x - margin)), max(0, math.floor(y - margin))
    x1, y1 = min(img.width, math.ceil(x + w + margin)), min(img.height, math.ceil(y + h + margin))
    return _bgr(img.crop(x0, y0, max(1, x1 - x0), max(1, y1 - y0))), x0, y0


def aligned(img: pyvips.Image, row: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    """The 112 px crop of a face found at full-resolution `row` (YuNet row in photo px)."""
    x, y, w, h = row[:4]
    region, ox, oy = _region(img, x, y, w, h, margin=0.75 * max(w, h))
    shifted = row.copy()
    shifted[4:14:2] -= ox
    shifted[5:14:2] -= oy
    # a similarity transform of the five landmarks onto the template (what SFace's alignCrop does)
    pts = shifted[4:14].reshape(5, 2).astype(np.float32)
    matrix, _ = cv2.estimateAffinePartial2D(pts, TEMPLATE, method=cv2.LMEDS)
    if matrix is None:  # degenerate landmarks: the plain squared box is still a usable sample
        return _squared(img, x, y, w, h)
    return np.asarray(cv2.warpAffine(region, matrix, (CROP, CROP), flags=cv2.INTER_LINEAR))


def _squared(img: pyvips.Image, x: float, y: float, w: float, h: float) -> np.ndarray[Any, Any]:
    side = max(w, h)
    square, _, _ = _region(img, x + w / 2 - side / 2, y + h / 2 - side / 2, side, side, 0)
    return cv2.resize(square, (CROP, CROP), interpolation=cv2.INTER_AREA)


def manual_crop(img: pyvips.Image, box: dict[str, float]) -> np.ndarray[Any, Any]:
    """The 112 px crop of a box the user drew. Landmarks come from YuNet inside the box when it
    finds a face there; otherwise (a profile, a sketch) the box is squared and resized.
    shortcut: no alignment without landmarks, upgrade if drawn boxes turn out tilted often."""
    x, y = box["x"] * img.width, box["y"] * img.height
    w, h = box["w"] * img.width, box["h"] * img.height
    region, ox, oy = _region(img, x, y, w, h, margin=0.25 * max(w, h))
    # YuNet sees at most MANUAL_LONG_SIDE px: a big box on a large master must not become a
    # huge float input (Pi memory)
    shrink = min(1.0, MANUAL_LONG_SIDE / max(region.shape[:2]))
    small = np.asarray(
        cv2.resize(region, None, fx=shrink, fy=shrink, interpolation=cv2.INTER_AREA), np.uint8
    )
    cx, cy = (x + w / 2 - ox) * shrink, (y + h / 2 - oy) * shrink
    inside = [
        r
        for r in imaging.yunet_rows(small)
        if abs(r[0] + r[2] / 2 - cx) < w * shrink / 2 and abs(r[1] + r[3] / 2 - cy) < h * shrink / 2
    ]
    if not inside:
        return _squared(img, x, y, w, h)
    row = np.asarray(max(inside, key=lambda r: r[2] * r[3]), np.float64).copy()
    row[:14] /= shrink  # back to region px, then to photo px: positions move, sizes do not
    row[0:2] += (ox, oy)
    row[4:14:2] += ox
    row[5:14:2] += oy
    return aligned(img, row)


def detect(
    img: pyvips.Image, rows: Rows = imaging.yunet_rows
) -> list[tuple[dict[str, float], Any]]:
    """Faces on the oriented photo: (normalised box, 112 px crop), left to right."""
    side = DETECT_LEAN_SIDE if lowmem.active() else DETECT_LONG_SIDE
    thumb = img.thumbnail_image(side, height=side, size="down", no_rotate=True)
    scale = img.width / thumb.width
    found = []
    for r in rows(_bgr(thumb)):
        row = np.asarray(r, np.float64).copy()
        row[:14] *= scale  # the score stays
        x0, y0 = max(0.0, row[0]), max(0.0, row[1])
        x1, y1 = min(float(img.width), row[0] + row[2]), min(float(img.height), row[1] + row[3])
        if (x1 - x0) / img.width < MIN_BOX or (y1 - y0) / img.height < MIN_BOX:
            continue
        box = {
            "x": float(x0 / img.width),
            "y": float(y0 / img.height),
            "w": float((x1 - x0) / img.width),
            "h": float((y1 - y0) / img.height),
        }
        found.append((box, aligned(img, row)))
    return sorted(found, key=lambda f: f[0]["x"])


# --- embeddings -------------------------------------------------------------------------------


BUILTINS = [  # (id, kind, licence): in the image, never a runner's id
    ("yunet-2026may", "detect", "MIT"),
    (SFACE_ID, "embed", "Apache-2.0"),
]
REEMBED_WHEN_READY = "reembed_when_ready"  # the active runner changed pack: re-embed once ready


def queue_reembed(db: Session) -> Job:
    """A re-embed job for the active embedder, unless one is waiting."""
    job = db.scalar(select(Job).where(Job.kind == "re_embed", Job.status == JobStatus.QUEUED))
    if job is None:
        job = Job(kind="re_embed", payload={})
        db.add(job)
    return job


def rekey(db: Session, row: Model, got: dict[str, Any]) -> Model:
    """The runner at `row.url` now serves another pack: its row takes the new id, and if it was
    the active embedder that follows, to be re-embedded once the pack is ready; vectors of the
    old pack stay (switching back makes them usable again). An id registered elsewhere or
    built in is never taken over."""
    if db.get(Model, got["id"]) is not None or any(got["id"] == i for i, _, _ in BUILTINS):
        return row
    new = Model(id=got["id"], kind="embed", location="runner", url=row.url, licence=got["licence"])
    if active_model(db) == row.id:
        db.merge(Setting(key="embedder", value=new.id))
        db.merge(Setting(key=REEMBED_WHEN_READY, value=new.id))
    db.delete(row)
    db.add(new)
    db.flush()
    return new


def follow_runner(db: Session, row: Model, dev: Device | None) -> Model:
    """Bring a runner's row in line with the pack it serves now (read at `dev`, the address that
    proved itself): a changed pack re-keys the row, and once the active pack is ready one
    re-embed is queued. Run by every face batch, the Models page and the app's start, so face
    work never waits for someone to open Settings."""
    got = runners.info(row.url or "", dev)
    first_cut = got["threshold"] is not None and db.get(Setting, f"threshold:{got['id']}") is None
    flagged = got["ready"] and db.get(Setting, REEMBED_WHEN_READY) is not None
    if got["id"] != row.id or first_cut or flagged:
        # about to write: SQLite's write lock before reading what to change, so two follows at
        # once (a face batch and the Models page) neither both re-key nor see the other's new row
        # as "taken". Only then: an unchanged pack writes nothing and holds no lock.
        touch = update(Model).where(Model.id == row.id).values(url=Model.url)
        if not db.execute(touch.execution_options(synchronize_session=False)).rowcount:  # type: ignore[attr-defined]
            found = db.scalar(select(Model).where(Model.url == row.url))
            if found is None:  # removed meanwhile
                raise runners.RunnerError("model_unavailable")
            row = found  # re-keyed by the other one meanwhile
    if got["id"] != row.id and got["kind"] == "embed":
        row = rekey(db, row, got)
        if row.id != got["id"]:  # that pack's id is registered at another address: say so
            raise runners.RunnerError("runner_pack_taken")
    if got["id"] == row.id and got["threshold"] is not None:  # the pack's own cut-off, at once
        db.merge(Setting(key=f"threshold:{row.id}", value=float(got["threshold"])))
    # read again under the lock: the other follow may have queued the re-embed meanwhile
    fresh = select(Setting).where(Setting.key == REEMBED_WHEN_READY)
    flag = db.scalars(fresh.execution_options(populate_existing=True)).first()
    if flag and got["ready"] and got["id"] == row.id == active_model(db) == flag.value:
        queue_reembed(db)
        db.delete(flag)
        db.flush()
    return row


def follow_compose_runner(engine: Engine, tries: int = 30, wait: float = 10.0) -> None:
    """At the app's start: once the compose runner answers (it may start later), follow a pack
    it changed while the app was down. Gives up quietly after `tries`."""
    for attempt in range(tries):
        if attempt:
            time.sleep(wait)
        url = runners.default_url()
        with Session(engine) as s:
            row = s.scalar(select(Model).where(Model.url == url)) if url else None
            if row is None:
                return
            try:
                follow_runner(s, row, runners.check(url or "", s.info))
            except runners.RunnerError:
                continue  # not up yet, or not proved: try again
            s.commit()
            return


def active_model(db: Session) -> str:
    row = db.get(Setting, "embedder")
    return SFACE_ID if row is None else str(row.value)


def threshold(db: Session, model_id: str) -> float:
    """Cosine above which two faces count as the same person, per embedder (a runner reports
    its own in `/info`, saved when the runner is registered or probed)."""
    row = db.get(Setting, f"threshold:{model_id}")
    if row is not None and isinstance(row.value, int | float):
        return float(row.value)
    return SFACE_THRESHOLD if model_id == SFACE_ID else DEFAULT_THRESHOLD


Ymd = tuple[int | None, int | None, int | None]  # year, month, day: the finer parts may be missing


def stage_for(birth: Ymd, photo: Ymd, thresholds: tuple[int, int] = STAGE_THRESHOLDS) -> str:
    """Life stage from age in the photo: under 13 childhood, 13-25 youth, 26 up adulthood
    (thresholds are the settings `stage_thresholds`). The age is the difference of the years;
    when both dates have a month, one less if the birthday had not come yet (compared by day only
    when both have one). `unknown` when either year is missing."""
    (by, bm, bd), (py, pm, pd) = birth, photo
    if by is None or py is None:
        return "unknown"
    age = py - by
    if bm and pm:
        age -= (pm, pd if pd and bd else 0) < (bm, bd if pd and bd else 0)
    return "childhood" if age < thresholds[0] else "youth" if age < thresholds[1] else "adulthood"


def birth_of(person: Person) -> Ymd:
    return person.birth_year, person.birth_month, person.birth_day


def stage_thresholds(db: Session) -> tuple[int, int]:
    row = db.get(Setting, "stage_thresholds")
    try:
        youth, adult = row.value if row else STAGE_THRESHOLDS
        return int(youth), int(adult)
    except TypeError, ValueError:
        return STAGE_THRESHOLDS


def photo_date(photo: Photo) -> Ymd:
    """The photo's date at the precision it was given: a month only for kinds `month` and
    `exact`, a day only for `exact` (a season or a year range has no month to count from)."""
    f = photo.date_from or ""
    if not f[:4].isdigit():
        return None, None, None
    month = int(f[5:7]) if photo.date_kind in ("month", "exact") and f[5:7].isdigit() else None
    day = int(f[8:10]) if month and photo.date_kind == "exact" and f[8:10].isdigit() else None
    return int(f[:4]), month, day


def embed(db: Session, model_id: str, crop: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
    """L2-normalised float32 vector of a 112 px crop from `model_id`, so cosine is a dot product."""
    if model_id == SFACE_ID:
        vec = np.asarray(_sface()(crop), np.float32).ravel()
    else:
        row = db.get(Model, model_id)
        if row is None or row.location != "runner" or not row.url:
            raise EmbedError("model_unavailable")
        dev = None
        try:
            # db.info lives as long as this Session: one job or one request, never the process
            dev = runners.check(row.url, db.info)  # the compose runner proves itself per batch
            if dev is not None and not db.info.get(("followed", row.url)):
                db.info[("followed", row.url)] = True  # once per batch, like the proof
                if follow_runner(db, row, dev).id != model_id:
                    raise runners.RunnerError("runner_pack_changed")  # no crop as the old pack
            vec = runners.embed(row.url, model_id, crop, dev)
        except runners.RunnerError as e:
            if dev is not None:  # any failure: the next crop proves again
                db.info.pop(("proved", dev.origin), None)
            if str(e) == "runner_key_missing":
                db.info["runner_key_missing"] = True  # a setup fault: the job reports it
            raise EmbedError(str(e)) from e
    norm = float(np.linalg.norm(vec))
    if not np.isfinite(vec).all() or norm == 0:
        raise EmbedError("embedding_invalid")
    return vec / norm


Vector = tuple[str, np.ndarray[Any, Any]]  # the model, what it made of a crop


def vector(db: Session, crop: np.ndarray[Any, Any]) -> Vector | None:
    """`crop` embedded with the active model. A model that is down gives None: the sample is kept
    without a vector (the re-embed job fills it in later) instead of losing the box. Call it
    before the first write: it may ask another computer, and nobody may wait for that with the
    write lock held. So it commits what following a changed runner wrote."""
    model_id = active_model(db)
    try:
        vec = model_id, embed(db, model_id, crop)
    except EmbedError:
        vec = None
    db.commit()
    return vec


def store_vector(db: Session, sample_id: str, vec: Vector | None) -> None:
    if vec is None:
        return
    db.merge(FaceEmbedding(sample_id=sample_id, model_id=vec[0], vector=vec[1].tobytes()))
    if vec[0] != active_model(db):  # switched meanwhile: its re-embed job may be over already
        queue_reembed(db)


def rank(
    query: np.ndarray[Any, Any], samples: list[tuple[str, np.ndarray[Any, Any]]], threshold: float
) -> list[tuple[str, float]]:
    """People by their best-matching sample, best first, above `threshold` (cosine of unit
    vectors). One person with many unlike samples is normal: only the best one counts."""
    best: dict[str, float] = {}
    if samples:
        scores = np.stack([v for _, v in samples]) @ query
        for (person, _), score in zip(samples, scores.tolist(), strict=True):
            if score >= threshold and score > best.get(person, -1.0):
                best[person] = score
    return sorted(best.items(), key=lambda kv: -kv[1])


def matches(db: Session, sample_id: str, model_id: str) -> list[tuple[str, float]]:
    """People whose named samples look like this sample, best first (`rank`). Only samples the
    user named count: an automatic tag sits on the box (`auto_person_id`), never on a sample."""
    own = db.get(FaceEmbedding, (sample_id, model_id))
    if own is None:  # not embedded yet (model down): nothing to compare
        return []
    rows = db.execute(
        select(FaceSample.person_id, FaceEmbedding.vector)
        .join(FaceEmbedding, FaceEmbedding.sample_id == FaceSample.id)
        .where(
            FaceEmbedding.model_id == model_id,
            FaceSample.person_id.is_not(None),
            FaceSample.id != sample_id,
        )
    )
    # shortcut: brute force over every named sample, thousands is trivial, upgrade past ~100k
    query = np.frombuffer(own.vector, np.float32)
    named = [(p, np.frombuffer(v, np.float32)) for p, v in rows if p]
    named = [(p, v) for p, v in named if v.shape == query.shape]  # a stale other-size vector
    return rank(query, named, threshold(db, model_id))


def auto_tag_setting(db: Session) -> tuple[bool, float]:
    """(on, margin above the embedder's threshold); default on at the "likely" bar. A margin,
    not a cosine, so a saved choice keeps its meaning after an embedder switch."""
    row = db.get(Setting, "auto_tag")
    value = row.value if row is not None and isinstance(row.value, dict) else {}
    try:
        return bool(value.get("enabled", True)), float(value.get("margin", LIKELY_MARGIN))
    except TypeError, ValueError:
        return True, LIKELY_MARGIN


def auto_tag(db: Session, photo_id: str, new: list[PhotoFace]) -> None:
    """Tag each of the photo's `new` faces with its best match at or above the bar, as an
    unconfirmed guess (`auto_person_id`). A person gets at most one face per photo: the best
    score wins, and people already named or guessed on the photo are skipped. Flushes only."""
    enabled, margin = auto_tag_setting(db)
    if not enabled or not new:
        return
    model_id = active_model(db)
    bar = threshold(db, model_id) + margin
    boxes = list(db.scalars(select(PhotoFace).where(PhotoFace.photo_id == photo_id)))
    named = select(FaceSample.person_id).where(FaceSample.id.in_([f.sample_id for f in boxes]))
    taken = {p for p in db.scalars(named) if p} | {f.auto_person_id for f in boxes}
    best = []
    for face in new:
        found = matches(db, face.sample_id, model_id)
        if found and found[0][1] >= bar and found[0][0] not in (face.rejected or []):
            best.append((found[0][1], face, found[0][0]))
    for _, face, person in sorted(best, key=lambda t: -t[0]):
        if person not in taken:
            face.auto_person_id = person
            taken.add(person)
    db.flush()


UNFINISHED = ("processing", "review", "ready")  # exported photos are never tagged afterwards


def tag_person(db: Session, person_id: str) -> int:
    """The person gained a named sample: guess them (`auto_person_id`) on still-unnamed, unguessed
    faces of unfinished photos whose best match among all named samples is this person, at or
    above the bar, unless the user rejected them for that face. One face per photo (the best),
    none on a photo where the person is already named or guessed. Stored vectors only (no
    embedder call), one matrix product. Commits; returns how many faces were tagged."""
    enabled, margin = auto_tag_setting(db)
    if not enabled or db.get(Person, person_id) is None:
        return 0
    model_id = active_model(db)
    bar = threshold(db, model_id) + margin
    every = db.execute(
        select(FaceSample.person_id, FaceEmbedding.vector)
        .join(FaceEmbedding, FaceEmbedding.sample_id == FaceSample.id)
        .where(FaceEmbedding.model_id == model_id, FaceSample.person_id.is_not(None))
    ).all()
    own = [v for p, v in every if p == person_id]
    if not own:
        return 0
    size = len(own[0])
    named = [(p, v) for p, v in every if len(v) == size]  # a stale other-size vector
    rows = db.execute(
        select(PhotoFace, FaceEmbedding.vector)
        .join(FaceSample, FaceSample.id == PhotoFace.sample_id)
        .join(FaceEmbedding, FaceEmbedding.sample_id == FaceSample.id)
        .join(Photo, Photo.id == PhotoFace.photo_id)
        .where(
            FaceEmbedding.model_id == model_id,
            FaceSample.person_id.is_(None),
            PhotoFace.auto_person_id.is_(None),
            Photo.status.in_(UNFINISHED),
        )
    ).all()
    faces_ = [(f, v) for f, v in rows if len(v) == size and person_id not in (f.rejected or [])]
    if not faces_:
        return 0
    # shortcut: one dense (faces x named samples) product, fine for tens of thousands of each;
    # upgrade to chunks if an install holds far more
    query = np.stack([np.frombuffer(v, np.float32) for _, v in faces_])
    scores = query @ np.stack([np.frombuffer(v, np.float32) for _, v in named]).T
    winner, top = scores.argmax(axis=1), scores.max(axis=1)
    on_photo = select(PhotoFace.photo_id).join(FaceSample, FaceSample.id == PhotoFace.sample_id)
    taken = set(db.scalars(on_photo.where(FaceSample.person_id == person_id)))
    taken |= set(
        db.scalars(select(PhotoFace.photo_id).where(PhotoFace.auto_person_id == person_id))
    )
    best: dict[str, tuple[float, PhotoFace]] = {}
    for (face, _), w, score in zip(faces_, winner.tolist(), top.tolist(), strict=True):
        if named[w][0] != person_id or score < bar or face.photo_id in taken:
            continue
        if score > best.get(face.photo_id, (-1.0, face))[0]:
            best[face.photo_id] = (score, face)
    for _, face in best.values():
        face.auto_person_id = person_id
    db.commit()
    return len(best)


def enqueue_tag_person(db: Session, person_id: str) -> None:
    """Queue `tag_person` unless one for this person is already waiting (ids only in payloads)."""
    waiting = select(Job.id).where(
        Job.kind == "auto_tag_person",
        Job.status == JobStatus.QUEUED,
        Job.payload["person_id"].as_string() == person_id,
    )
    if db.scalar(waiting) is None:
        db.add(Job(kind="auto_tag_person", payload={"person_id": person_id}))


def auto_tag_person(payload: dict[str, Any]) -> None:
    """Job: `tag_person`."""
    data = Settings.from_env().data
    engine = make_engine(data / "immascan.db")
    try:
        with Session(engine) as s:
            tag_person(s, str(payload["person_id"]))
    finally:
        engine.dispose()


# --- rows -------------------------------------------------------------------------------------


def add_face(
    db: Session,
    data: Path,
    photo: Photo,
    box: dict[str, float],
    crop: np.ndarray[Any, Any],
    vec: Vector | None,
    confirmed: bool,
    *,
    at_ms: int | None = None,
    seconds: int | None = None,
) -> PhotoFace:
    """`at_ms` and `seconds`: see `PhotoFace`, for videos."""
    sample = FaceSample(crop_path="", source_photo_id=photo.id)
    db.add(sample)
    db.flush()
    sample.crop_path = f"faces/{sample.id}.png"
    store_vector(db, sample.id, vec)
    face = PhotoFace(
        photo_id=photo.id, box=box, sample_id=sample.id, confirmed=confirmed,
        at_ms=at_ms, seconds=seconds,
    )  # fmt: skip
    db.add(face)
    db.flush()
    # shortcut: the PNG lands before the caller commits, so a crash in between leaves a crop only
    # "Delete all face data" reaches; upgrade with a startup sweep of faces/ against the table.
    (data / "faces").mkdir(exist_ok=True)
    if not cv2.imwrite(str(data / sample.crop_path), crop):
        raise OSError("crop not written")
    return face


def _reclaim(db: Session, photo: Photo, found: Vector | None) -> FaceSample | None:
    """A named sample of this photo that lost its box (the photo was cut again) and clearly looks
    like the face `found`: it takes the new box, so the name survives the re-crop."""
    if found is None:
        return None
    model_id, vec = found
    boxed = select(PhotoFace.sample_id)
    orphans = db.execute(
        select(FaceSample, FaceEmbedding.vector)
        .join(FaceEmbedding, FaceEmbedding.sample_id == FaceSample.id)
        .where(
            FaceSample.source_photo_id == photo.id,
            FaceSample.person_id.is_not(None),
            FaceSample.id.not_in(boxed),
            FaceEmbedding.model_id == model_id,
        )
    )
    bar = threshold(db, model_id) + LIKELY_MARGIN
    scored = [
        (float(np.frombuffer(v, np.float32) @ vec), s)
        for s, v in orphans
        if len(v) == vec.nbytes  # a vector of another size is not comparable
    ]
    score, sample = max(scored, key=lambda t: t[0], default=(0.0, None))
    return sample if score >= bar else None


def detect_photo(db: Session, data: Path, photo: Photo, rows: Rows = imaging.yunet_rows) -> int:
    """Add the faces not yet on the photo (idempotent: a crashed job is simply run again).
    Returns how many were added."""
    photo_id, seen = photo.id, (photo.master_path, photo.rect, photo.rotation)
    found = with_vectors(db, photo, detect(oriented(data, photo), rows))
    if not found:
        return 0
    # take the write lock, then look again: the boxes are those of the photo as it lay before
    held = db.execute(update(Photo).where(Photo.id == photo_id).values(id=photo_id))
    if held.rowcount:  # type: ignore[attr-defined]
        db.refresh(photo)
    if not held.rowcount or (  # type: ignore[attr-defined]
        (photo.master_path, photo.rect, photo.rotation) != seen
    ):  # deleted, or turned or cut again, which queued a new search
        db.rollback()
        return 0
    added = add_found(db, data, photo, found)
    db.commit()
    return added


Found = tuple[dict[str, float], np.ndarray[Any, Any], Vector | None]  # box, crop


def _new[T: tuple[Any, ...]](db: Session, photo: Photo, found: list[T]) -> list[T]:
    """Those of `found` (a box first) that the photo does not have yet."""
    stored = [f.box for f in db.scalars(select(PhotoFace).where(PhotoFace.photo_id == photo.id))]
    stored += photo.rejected_boxes or []  # a box the user deleted stays deleted
    return [f for f in found if all(box_iou(f[0], s) < SAME_FACE_IOU for s in stored)]


def with_vectors(
    db: Session, photo: Photo, found: list[tuple[dict[str, float], np.ndarray[Any, Any]]]
) -> list[Found]:
    """What `detect` found and the photo does not have yet, ready for `add_found`. See `vector`."""
    return [(box, crop, vector(db, crop)) for box, crop in _new(db, photo, found)]


def add_found(db: Session, data: Path, photo: Photo, found: list[Found]) -> int:
    """Add the faces that the photo does not have yet. Does not commit."""
    added = 0
    unnamed: list[PhotoFace] = []
    for box, crop, vec in _new(db, photo, found):
        if known := _reclaim(db, photo, vec):
            db.add(PhotoFace(photo_id=photo.id, box=box, sample_id=known.id, confirmed=True))
            db.flush()
        else:
            unnamed.append(add_face(db, data, photo, box, crop, vec, confirmed=False))
        added += 1
    auto_tag(db, photo.id, unnamed)
    return added


def drop_boxes(db: Session, photo_id: str) -> list[str]:
    """Delete a photo's boxes and the samples nobody named; named samples stay (FR-35).
    Flushes, does not commit; the caller deletes the returned crop files after its commit."""
    crops = []
    for face in list(db.scalars(select(PhotoFace).where(PhotoFace.photo_id == photo_id))):
        sample = db.get(FaceSample, face.sample_id)
        db.delete(face)
        db.flush()  # before the sample: its delete cascades to the box
        if sample is not None and sample.person_id is None:
            crops.append(sample.crop_path)
            db.delete(sample)
    db.flush()
    return crops


def turn_boxes(db: Session, photo_id: str, degrees: int) -> None:
    """The photo was turned `degrees` clockwise: its boxes follow, and it is searched again
    (a sideways photo finds few faces)."""
    for face in db.scalars(select(PhotoFace).where(PhotoFace.photo_id == photo_id)):
        face.box = rotate_box(face.box, degrees)
    if (photo := db.get(Photo, photo_id)) is not None and photo.rejected_boxes:
        photo.rejected_boxes = [rotate_box(b, degrees) for b in photo.rejected_boxes]
    enqueue_detect(db, photo_id)


def unlink_crops(data: Path, crops: list[str]) -> None:
    for rel in crops:
        (data / rel).unlink(missing_ok=True)


def embed_missing(db: Session, data: Path, job: dict[str, Any] | None = None) -> int:
    """Embed every sample that has no vector from the active model, from its stored crop (a
    model switch, or a runner that was down). Old vectors stay. Stops at the first embedder
    error so a dead runner is not asked thousands of times; the job fails and can be retried.
    Returns how many were embedded."""
    model_id = active_model(db)
    have = select(FaceEmbedding.sample_id).where(FaceEmbedding.model_id == model_id)
    todo = db.execute(
        select(FaceSample.id, FaceSample.crop_path).where(FaceSample.id.not_in(have))
    ).all()
    done = 0
    for n, (sample_id, path) in enumerate(todo, 1):
        if n > 1:  # the previous item is committed (or skipped)
            jobs.report(job or {}, (n - 1) / len(todo))
        crop = cv2.imread(str(data / path))
        if crop is None or crop.shape[:2] != (CROP, CROP):  # a lost or foreign file
            continue
        try:
            vec = embed(db, model_id, crop)
        except EmbedError as e:
            db.commit()
            raise jobs.JobError(str(e)) from e
        db.merge(FaceEmbedding(sample_id=sample_id, model_id=model_id, vector=vec.tobytes()))
        done += 1
        db.commit()  # per item: no write lock is held while the next one asks the embedder
    return done


def re_embed(payload: dict[str, Any]) -> None:
    """Job: `embed_missing` for the active embedder."""
    data = Settings.from_env().data
    engine = make_engine(data / "immascan.db")
    try:
        with Session(engine) as s:
            embed_missing(s, data, payload)
    finally:
        engine.dispose()


def enqueue_detect(db: Session, photo_id: str) -> Job:
    """Queue a detection for the photo unless one is already waiting; a video is looked through
    again for its faces."""
    if db.get(Video, photo_id) is not None:
        from immascan_api import video_scan  # it imports this module

        return video_scan.look(db, photo_id, faces=True)
    # shortcut: two jobs may run at once when IMMASCAN_WORKERS > 1, a rare doubled box
    return jobs.enqueue_once(db, "photo_faces", photo_id)


def photo_faces(payload: dict[str, Any]) -> None:
    """Job: detect faces on one photo."""
    data = Settings.from_env().data
    engine = make_engine(data / "immascan.db")
    try:
        with Session(engine) as s:
            if (photo := s.get(Photo, payload["photo_id"])) is None:
                return  # deleted meanwhile
            detect_photo(s, data, photo)
            if s.info.get("runner_key_missing"):  # boxes are saved; their vectors wait
                raise jobs.JobError("runner_key_missing")
    finally:
        engine.dispose()


jobs.HANDLERS |= {
    "photo_faces": photo_faces,
    "re_embed": re_embed,
    "auto_tag_person": auto_tag_person,
}

# --- API --------------------------------------------------------------------------------------

router = APIRouter(prefix="/api", tags=["faces"], dependencies=[Depends(require_session)])


class FaceOut(BaseModel):
    id: str
    box: Box
    sample_id: str
    person_id: str | None
    stage: str
    confirmed: bool
    auto_person_id: str | None  # an automatic guess, shown as "auto" until confirmed or changed
    at_ms: int | None  # in a video: the frame of `box`, and about how long the face is on screen
    seconds: int | None


def _out(face: PhotoFace, sample: FaceSample) -> FaceOut:
    return FaceOut(
        id=face.id, box=Box(**face.box), sample_id=sample.id, person_id=sample.person_id,
        stage=sample.stage, confirmed=face.confirmed, auto_person_id=face.auto_person_id,
        at_ms=face.at_ms, seconds=face.seconds,
    )  # fmt: skip


def _photo(db: Session, photo_id: str) -> Photo:
    if (photo := db.get(Photo, photo_id)) is None:
        raise HTTPException(404, "photo_not_found")
    return photo


def get_face(db: Session, face_id: str) -> tuple[PhotoFace, FaceSample]:
    face = db.get(PhotoFace, face_id)
    sample = db.get(FaceSample, face.sample_id) if face else None
    if face is None or sample is None:
        raise HTTPException(404, "face_not_found")
    return face, sample


@router.get("/photos/{photo_id}/faces")
def list_faces(photo_id: str, db: Db) -> list[FaceOut]:
    _photo(db, photo_id)
    rows = db.execute(
        select(PhotoFace, FaceSample)
        .join(FaceSample, FaceSample.id == PhotoFace.sample_id)
        .where(PhotoFace.photo_id == photo_id)
        .order_by(PhotoFace.seconds.desc(), PhotoFace.id)  # a photo's have no seconds
    )
    return [_out(f, s) for f, s in rows]


class NewFace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    box: Box


@router.post("/photos/{photo_id}/faces", status_code=201, dependencies=[Depends(with_room)])
def add_manual_face(photo_id: str, body: NewFace, db: Db) -> FaceOut:
    photo = _photo(db, photo_id)
    photo_meta.no_video(photo)
    data = Settings.from_env().data
    box = body.box.model_dump()
    crop = manual_crop(_in_request(data, photo), box)
    vec = vector(db, crop)
    face = add_face(db, data, _photo(db, photo_id), box, crop, vec, confirmed=True)
    db.commit()
    return _out(face, db.get_one(FaceSample, face.sample_id))


@router.post("/photos/{photo_id}/faces/detect", status_code=202)
def redetect(photo_id: str, db: Db) -> jobs.JobOut:
    _photo(db, photo_id)
    job = enqueue_detect(db, photo_id)
    db.commit()
    return jobs.JobOut.model_validate(job)


class FacePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    box: Box | None = None
    person_id: str | None = None  # null clears the name
    stage: Stage | None = None
    confirmed: bool | None = None


@router.patch("/faces/{face_id}")
def patch_face(face_id: str, body: FacePatch, db: Db) -> FaceOut:
    face, sample = get_face(db, face_id)
    if body.box is not None:  # a moved box is a new picture: new crop, new vector
        photo_meta.no_video(_photo(db, face.photo_id))  # its frame is not kept
        data = Settings.from_env().data
        with room(db):
            face, sample = get_face(db, face_id)  # it may have gone while this waited
            box = body.box.model_dump()
            crop = manual_crop(_in_request(data, _photo(db, face.photo_id)), box)
            vec = vector(db, crop)
            face, sample = get_face(db, face_id)  # or since then
            face.box = box
            cv2.imwrite(str(data / sample.crop_path), crop)
            db.query(FaceEmbedding).filter_by(sample_id=sample.id).delete()
            store_vector(db, sample.id, vec)
        face.confirmed = True
    if "person_id" in body.model_fields_set and body.person_id is None and face.auto_person_id:
        face.rejected = [*(face.rejected or []), face.auto_person_id]  # "Not this person"
    if "person_id" in body.model_fields_set or body.confirmed is not None:
        face.auto_person_id = None  # the user decided: confirming is setting that person
    if "person_id" in body.model_fields_set:
        if body.person_id is None:
            sample.person_id, face.confirmed = None, False
            if body.stage is None:
                sample.stage = "unknown"
        else:
            if (person := db.get(Person, body.person_id)) is None:
                raise HTTPException(404, "person_not_found")
            changed = sample.person_id != person.id
            sample.person_id, face.confirmed = person.id, True
            enqueue_tag_person(db, person.id)  # a new sample: look for them on other photos
            if body.stage is None and changed:  # a new name means a new age; the user may edit
                photo = _photo(db, face.photo_id)
                sample.stage = stage_for(birth_of(person), photo_date(photo), stage_thresholds(db))
    if body.stage is not None:
        sample.stage = body.stage
    if body.confirmed is not None:
        face.confirmed = body.confirmed
    db.commit()
    return _out(face, sample)


@router.delete("/faces/{face_id}", status_code=204)
def delete_face(face_id: str, db: Db) -> None:
    face, sample = get_face(db, face_id)
    photo = db.get(Photo, face.photo_id)
    seen = (photo.rejected_boxes or []) if photo else []
    if photo is not None and not any(box_iou(face.box, r) >= SAME_FACE_IOU for r in seen):
        photo.rejected_boxes = [*seen, face.box]  # an overlapping one already covers it
    db.delete(face)
    db.flush()
    if sample.person_id is None:
        db.delete(sample)
        crop = sample.crop_path
    else:  # a named sample is data the user built up; only its box on this photo goes
        crop = None
    db.commit()
    if crop:
        unlink_crops(Settings.from_env().data, [crop])
