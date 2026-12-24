"""Looking through a video (m37): its poster and the strip of ten pictures, then who is in it.

One low-priority job (`video_scan`, payload {}) for all videos, one step at a time: prepare (an
MPEG stream is remuxed first), 120 s of video per face step, the end. What a step made counts from
the commit at its end, under the write lock and only if the video is still the one it started with;
the state between the face steps is `data/work/<photo_id>/faces.npz`, biometric data like `faces/`.
"""

import errno
import logging
import math
import shutil
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, NamedTuple

import cv2
import numpy as np
import pyvips
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy import Engine, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from immascan_api import disc_store, faces, jobs, lowmem, split, video_faces, video_tools
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine
from immascan_api.discs import CHUNK_FREE
from immascan_api.models import (
    FaceEmbedding,
    FaceSample,
    Job,
    JobStatus,
    Photo,
    PhotoFace,
    PhotoOriginal,
    Setting,
    Video,
)

log = logging.getLogger(__name__)
KIND = "video_scan"
SETTING = "video_faces"
SLICE_MS = 120_000  # of video per face step
MAX_TRIES = 2  # a step that kills its process this often ends the scan
PICTURES, STRIP_HEIGHT = 10, 160
PICTURE_SECONDS = 10  # of video read per picture of a long one: a key frame is in it
FACES = 20  # of one frame, the largest: a slice holds all its crops in memory
DISK_FREE = 64 << 20  # with less than this, whatever fails is the disk's fault
# no clock to jump by, or one that restarts: remuxed first
REMUXED = (*video_tools.LONG, "mpegvideo")


def wanted(db: Session) -> bool:
    """Whether faces are searched in new videos."""
    row = db.get(Setting, SETTING)
    return row.value["enabled"] if row else not lowmem.active()


# --- the queue --------------------------------------------------------------------------------


def _todo(*what: Any) -> Any:
    return select(*what).where(Video.scan.in_(("waiting", "running")))


def _next(s: Session) -> str | None:
    """The one that is begun, else the oldest."""
    found: str | None = s.scalar(
        _todo(Video.photo_id).order_by(Video.scan != "running", Video.photo_id).limit(1)
    )
    return found


def _open() -> Any:
    return select(Job).where(
        Job.kind == KIND, Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING))
    )


def enqueue(s: Session) -> Job:
    """The open job, or a new one (a running one looks for more videos before it ends). Call it
    once the videos are written; the caller commits."""
    s.flush()
    job: Job | None = s.scalar(_open().order_by(Job.id).limit(1))
    if job is None:
        job = Job(kind=KIND, payload={})
        s.add(job)
        s.flush()
    return job


def is_open(s: Session) -> bool:
    return s.scalar(_open().limit(1)) is not None


def comes(s: Session) -> bool:
    """Somebody will look through the videos that wait: a job, or the import that queues it."""
    imports = select(Job.id).where(
        Job.kind == "disc_import", Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING))
    )
    return is_open(s) or s.scalar(imports.limit(1)) is not None


def look(s: Session, photo_id: str, faces: bool) -> Job:
    """Look through a video, again too. One that is being looked through in the same way goes on."""
    s.execute(
        update(Video)
        .where(Video.photo_id == photo_id, or_(Video.scan != "running", Video.scan_faces != faces))
        .values(scan="waiting", scan_faces=faces, position_ms=0, tries=0, scan_error=None)
    )
    return enqueue(s)


def resume(engine: Engine) -> None:
    """At start: go on with the videos that wait, also after a job that failed."""
    with Session(engine) as s:
        if _next(s):
            enqueue(s)
        s.commit()


def sweep(engine: Engine) -> None:
    """At start of the process that runs the jobs: what a crash left in the work folder."""
    with Session(engine) as s:
        _sweep(s, Settings.from_env().data, exports=True)


def _sweep(s: Session, data: Path, exports: bool = False) -> None:
    """The work folders of no video that is being looked through: they hold face data. Those of
    `exports` may be in use while jobs run."""
    begun = set(s.scalars(select(Video.photo_id).where(Video.scan == "running")))
    for folder in (data / "work").glob("*"):
        if folder.name not in begun and (exports or not folder.name.startswith("export-")):
            shutil.rmtree(folder, ignore_errors=True)


def forget_faces(s: Session) -> None:
    """ "Delete all face data", in its transaction: the searches that have found something end, and
    a repeated one must not bring back what is deleted. `drop_state` follows after the commit."""
    s.execute(
        update(Video)
        .where(Video.scan.in_(("waiting", "running")), Video.duration_ms.is_not(None))
        .values(scan_faces=False)
    )


def drop_state(data: Path) -> None:
    for state in (data / "work").glob("*/faces.*"):
        state.unlink(missing_ok=True)


# --- one step ---------------------------------------------------------------------------------


class _Lost(Exception):
    """The video was deleted, or is to be looked through in another way: the step is for nothing."""


class _Scan(NamedTuple):
    """The video as it was when the step began."""

    photo_id: str
    source: Path
    container: str
    codec: str
    faces: bool
    position: int
    duration: int  # 0 before `_prepare`
    folder: Path  # photos/<id>
    work: Path  # work/<id>

    @property
    def picture(self) -> tuple[Path, str]:
        """The file to read frames from, and its demuxer."""
        remuxed = self.container in REMUXED
        return (self.work / "work.mp4", "mov") if remuxed else (self.source, self.container)

    @property
    def frames(self) -> Path:
        """Exists once the video is prepared."""
        return self.work / "frames"

    @property
    def state(self) -> Path:
        return self.work / "faces.npz"


def _lock(s: Session, payload: dict[str, Any]) -> None:
    """Take the write lock, if this run still owns its job. What was read before is read anew."""
    s.rollback()
    if not jobs.owns(s, payload):
        s.rollback()
        raise jobs.JobLost("job_lost")


def _same(s: Session, payload: dict[str, Any], scan: _Scan) -> Video:
    """The video under the write lock, ready to take the result of the step."""
    _lock(s, payload)
    v = s.get(Video, scan.photo_id)
    if v is None or (v.scan, v.scan_faces) != ("running", scan.faces):
        raise _Lost
    file = s.scalar(select(PhotoOriginal.source_path).where(PhotoOriginal.photo_id == v.photo_id))
    if Path(file or "").name != scan.source.name:  # a better copy came
        raise _Lost
    return v


def _advance(
    s: Session, payload: dict[str, Any], scan: _Scan, made: Sequence[Path] = (), **values: Any
) -> None:
    v = _same(s, payload, scan)
    for file in made:  # under the write lock: not over the poster of a better copy
        file.replace(scan.folder / file.name)
    for name, value in values.items():
        setattr(v, name, value)
    v.tries = 0
    s.commit()


def _begin(s: Session, payload: dict[str, Any], data: Path, photo_id: str) -> _Scan | None:
    """Count the step before it runs. None: the video has stopped its process too often, or is
    gone."""
    _lock(s, payload)
    work = data / "work" / photo_id
    if (photo := s.get(Photo, photo_id)) is None or (v := photo.video) is None:
        s.rollback()  # deleted just now
        shutil.rmtree(work, ignore_errors=True)
        return None
    if v.scan == "waiting":
        shutil.rmtree(work, ignore_errors=True)  # of another file, or for other faces
        v.scan, v.position_ms, v.tries, v.scan_error = "running", 0, 0, None
    elif v.tries >= MAX_TRIES:
        log.warning("video %s stopped its scan %d times: left out", photo_id, v.tries)
        v.scan, v.scan_error = "failed", "crashed"
        s.commit()
        shutil.rmtree(work, ignore_errors=True)
        return None
    v.tries += 1
    original = photo.original
    assert original and original.source_path
    scan = _Scan(
        photo_id, data / original.source_path, v.container, v.video_codec, v.scan_faces,
        v.position_ms, v.duration_ms or 0, data / "photos" / photo_id, work,
    )  # fmt: skip
    s.commit()
    return scan


def _step(s: Session, payload: dict[str, Any], data: Path, photo_id: str) -> None:
    if (scan := _begin(s, payload, data, photo_id)) is None:
        return
    try:
        if not scan.frames.is_dir():
            _prepare(s, payload, data, scan)
        elif scan.faces and scan.position < scan.duration:
            _slice(s, payload, scan)
        else:
            _finish(s, payload, data, scan)
    except jobs.JobLost:
        raise
    except _Lost:
        s.rollback()
        shutil.rmtree(scan.work, ignore_errors=True)
    except Exception as e:
        _lock(s, payload)
        if (v := s.get(Video, photo_id)) is None:  # deleted: that is why
            s.rollback()
            shutil.rmtree(scan.work, ignore_errors=True)
            return
        full = (
            (isinstance(e, video_tools.VideoError) and e.code == "no_space")
            or (isinstance(e, OSError) and e.errno == errno.ENOSPC)
            or disc_store.free(data) < DISK_FREE
        )
        ours = isinstance(e, jobs.JobError | OSError | SQLAlchemyError)
        if full or (ours and not isinstance(e, FileNotFoundError)):
            # not the video's fault: the job fails, and a retry goes on with this step
            v.tries = 0
            s.commit()
            if full:
                raise jobs.JobError("disk_full") from e
            raise
        code = e.code if isinstance(e, video_tools.VideoError) else "crashed"
        if code == "no_memory" and v.tries < MAX_TRIES:  # `_begin` has counted this one
            s.commit()
            raise jobs.Again from e
        log.warning("looking through video %s failed: %s", photo_id, type(e).__name__)
        if v.scan == "running":  # else it is to be looked through once more
            v.scan = "failed"
            v.scan_error = code
        s.commit()
        shutil.rmtree(scan.work, ignore_errors=True)


def _frames(scan: _Scan, start_ms: int, seconds: int, dst: Path) -> list[tuple[int, Path]]:
    """`video_tools.frames`; a stretch that cannot be read (a hole in the disc) has none."""
    path, demuxer = scan.picture
    try:
        return video_tools.frames(path, demuxer, start_ms, seconds, dst, scan.codec)
    except video_tools.VideoError as e:
        if e.code != "unreadable":
            raise
        return []


def _prepare(s: Session, payload: dict[str, Any], data: Path, scan: _Scan) -> None:
    """The file to look through, its duration, poster and strip. No face model needed."""
    shutil.rmtree(scan.work, ignore_errors=True)
    pictures = scan.work / "pictures"
    pictures.mkdir(parents=True)
    values: dict[str, Any] = {}
    path, _ = scan.picture
    if path != scan.source:
        if disc_store.free(data) < scan.source.stat().st_size + CHUNK_FREE:
            raise jobs.JobError("disk_full")
        probe = video_tools.probe(scan.source, scan.container)
        # the picture alone: sound that MP4 cannot hold is no obstacle
        args = scan.source, path, probe, video_tools.Plan("mp4")
        try:
            whole = video_tools.remux(*args, to_look=True, count=probe.picture is not None)
        except video_tools.VideoError as e:  # a film with a wrong clock
            if probe.demuxer != "mpeg" or probe.picture or e.code not in ("unreadable", "changed"):
                raise
            whole = video_tools.remux(*args, to_look=True, count=True)
        if not whole:
            values["export_as"] = "original"
    duration = video_tools.duration_ms(path)
    times = [duration * (2 * i + 1) // (2 * PICTURES) for i in range(PICTURES)]
    spans = [(t, PICTURE_SECONDS) for t in times]
    if duration <= SLICE_MS:
        spans = [(0, math.ceil(duration / 1000))]
    found = {at: p for start, sec in spans for at, p in _frames(scan, start, sec, pictures)}
    if not found:
        raise video_tools.VideoError("unreadable")
    strip = [found[min(found, key=lambda at: abs(at - t))] for t in times]
    small = [pyvips.Image.thumbnail(str(p), 10_000, height=STRIP_HEIGHT) for p in strip]
    made = [_save(pyvips.Image.arrayjoin(small, across=PICTURES), pictures / "strip.jpg")]
    if poster := best(strip):  # else the one from the import stays
        side = split.PHOTO_PREVIEW_LONG_SIDE
        img = pyvips.Image.thumbnail(str(poster), side, height=side, size="down")
        made.append(_save(img, pictures / "preview.jpg"))
    _advance(s, payload, scan, made, duration_ms=duration, position_ms=0, **values)
    shutil.rmtree(pictures)
    scan.frames.mkdir()


def _save(img: pyvips.Image, path: Path) -> Path:
    img.colourspace("srgb").jpegsave(str(path), Q=90)
    return path


def best(pictures: list[Path]) -> Path | None:
    """The one with the most detail that is neither nearly black nor nearly white."""
    detail = {}
    for path in pictures:
        grey = pyvips.Image.thumbnail(str(path), 320).colourspace("b-w").numpy()
        if 30 <= grey.mean() <= 225:
            detail[path] = cv2.Laplacian(grey, cv2.CV_64F).var()
    return max(detail, key=lambda p: detail[p], default=None)


def _slice(s: Session, payload: dict[str, Any], scan: _Scan) -> None:
    """The faces of the next SLICE_MS of video."""
    model_id, position = faces.active_model(s), scan.position
    clusters = _clusters(scan, model_id) if position else None
    if clusters is None:
        bar = faces.threshold(s, model_id) + faces.LIKELY_MARGIN / 2
        clusters, position = video_faces.Clusters(bar, model_id), 0
    s.rollback()
    seen = []
    for at, path in _frames(scan, position, math.ceil(SLICE_MS / 1000), scan.frames):
        found = faces.detect(pyvips.Image.new_from_file(str(path)))
        path.unlink()
        seen.append((at, sorted(found, key=lambda f: -f[0]["w"] * f[0]["h"])[:FACES]))
    _lean()  # the face finder and the face vectors take ~100 MB each
    for at, found in seen:
        frame = [
            video_faces.Found(box, crop, _vector(s, model_id, crop), box["w"] * box["h"])
            for box, crop in found
        ]
        clusters.add(at, frame)
    _lean()
    _same(s, payload, scan)
    s.rollback()  # no write lock while the disk is waited for
    clusters.save(scan.state)  # before the position: a frame it has is not counted twice
    _advance(s, payload, scan, position_ms=min(position + SLICE_MS, scan.duration))


def _clusters(scan: _Scan, model_id: str) -> video_faces.Clusters | None:
    """What the steps before found; None when it is gone or from another face model."""
    if not scan.state.exists():
        return None
    clusters = video_faces.Clusters.load(scan.state)
    return clusters if clusters.model_id == model_id else None


def _lean() -> None:
    if lowmem.active():
        lowmem.release()


def _vector(s: Session, model_id: str, crop: np.ndarray[Any, Any]) -> video_faces.Vector:
    """Without vectors nobody can be told apart, so a model that is down fails the job; the video
    waits at its place. Commits what following a changed runner wrote: nobody may wait for a
    face model with the write lock held."""
    try:
        return faces.embed(s, model_id, crop)
    except faces.EmbedError as e:
        raise jobs.JobError(str(e)) from e
    finally:
        s.commit()


def _finish(s: Session, payload: dict[str, Any], data: Path, scan: _Scan) -> None:
    """The people found become faces of the photo, in one transaction with the end of the scan."""
    people: list[video_faces.Cluster] = []
    known: dict[str, video_faces.Vector] = {}
    model_id, crops, bar = "", [], 0.0
    if scan.faces:
        model_id = faces.active_model(s)
        if (clusters := _clusters(scan, model_id)) is None:
            _advance(s, payload, scan, position_ms=0)
            return
        if clusters.last < 0:  # its strip has pictures, so nobody has looked
            raise video_tools.VideoError("unreadable")
        bar = clusters.bar
        people = clusters.finish(_person_of(s, model_id))
        known = _known(s, data, scan.photo_id, model_id)
    v = _same(s, payload, scan)
    if scan.faces:
        crops = _store(s, data, v, people, known, model_id, bar)
    v.scan, v.position_ms, v.tries = "done", scan.duration, 0
    s.commit()
    faces.unlink_crops(data, crops)
    shutil.rmtree(scan.work, ignore_errors=True)


def _person_of(s: Session, model_id: str) -> Any:
    """Who a vector shows, at the bar of the automatic tags."""
    bar = faces.threshold(s, model_id) + faces.auto_tag_setting(s)[1]
    rows = s.execute(
        select(FaceSample.person_id, FaceEmbedding.vector)
        .join(FaceEmbedding, FaceEmbedding.sample_id == FaceSample.id)
        .where(FaceEmbedding.model_id == model_id, FaceSample.person_id.is_not(None))
    )
    named = [(p, np.frombuffer(v, np.float32)) for p, v in rows if p]

    def person_of(vector: video_faces.Vector) -> str | None:
        # a stale vector of another size is not comparable
        same = [(p, v) for p, v in named if v.shape == vector.shape]
        return next((p for p, _ in faces.rank(vector, same, bar)), None)

    return person_of


def _known(s: Session, data: Path, photo_id: str, model_id: str) -> dict[str, video_faces.Vector]:
    """The faces the photo has: face id -> vector, made from the crop where the model has none."""
    rows = s.execute(
        select(PhotoFace.id, FaceSample.crop_path, FaceEmbedding.vector)
        .join(FaceSample, FaceSample.id == PhotoFace.sample_id)
        .outerjoin(
            FaceEmbedding,
            (FaceEmbedding.sample_id == FaceSample.id) & (FaceEmbedding.model_id == model_id),
        )
        .where(PhotoFace.photo_id == photo_id)
    ).all()
    known = {}
    for face_id, path, stored in rows:
        if stored is not None:
            known[face_id] = np.frombuffer(stored, np.float32)
        elif (crop := cv2.imread(str(data / path))) is not None:
            known[face_id] = _vector(s, model_id, crop)
    return known


def _store(
    s: Session,
    data: Path,
    v: Video,
    people: list[video_faces.Cluster],
    known: dict[str, video_faces.Vector],
    model_id: str,
    bar: float,
) -> list[str]:
    """Faces the user has said something about stay and are only placed anew; the others are
    replaced. Returns the crop files to delete after the commit."""
    kept, crops = [], []
    for face in s.scalars(select(PhotoFace).where(PhotoFace.photo_id == v.photo_id)).all():
        sample = s.get_one(FaceSample, face.sample_id)
        if sample.person_id or face.confirmed or face.rejected:
            kept.append(face)
            continue
        crops.append(sample.crop_path)
        s.delete(face)
        s.flush()  # before the sample: its delete cascades to the box
        s.delete(sample)
    pairs = [
        (float(known[face.id] @ c.vector), n, i)
        for n, face in enumerate(kept)
        for i, c in enumerate(people)
        if face.id in known and known[face.id].shape == c.vector.shape
    ]
    placed: dict[int, int] = {}  # person of the video -> kept face
    for score, n, i in sorted(pairs, reverse=True):
        if score >= bar and i not in placed and n not in placed.values():
            placed[i] = n
    new = []
    # shortcut: a face marked "Not a face" can come back when the video is looked through again;
    # store its vector if users ask
    for i, c in enumerate(people):
        if i in placed:
            face = kept[placed[i]]
            face.at_ms, face.seconds, face.box = c.at_ms, c.seconds, c.box
        else:
            face = faces.add_face(
                s, data, s.get_one(Photo, v.photo_id), c.box, c.crop, confirmed=False,
                vec=(model_id, c.vector), at_ms=c.at_ms, seconds=c.seconds,
            )  # fmt: skip
            new.append(face)
    faces.auto_tag(s, v.photo_id, new)
    return crops


# --- the job ----------------------------------------------------------------------------------


def _left(s: Session) -> float:
    """The work ahead, in videos."""
    rows = s.execute(_todo(Video.scan, Video.position_ms, Video.duration_ms))
    return sum(1 - p / d if scan == "running" and d else 1.0 for scan, p, d in rows)


def video_scan(payload: dict[str, Any]) -> None:
    """Job: look through the waiting videos for a slice of time, one commit per step."""
    data = Settings.from_env().data
    engine = make_engine(data / "immascan.db")
    try:
        with Session(engine) as s:
            _lock(s, payload)
            if "_job" in payload:
                job_id = payload["_job"][0]
                if s.scalar(_open().where(Job.id < job_id).limit(1)):  # that one does the work
                    jobs.complete(s, payload)
                    s.commit()
                    return
                progress = s.get_one(Job, job_id).progress
            else:
                progress = 0.0
            s.commit()
            _sweep(s, data)
            end, left = time.monotonic() + jobs.SLICE_SECONDS, _left(s)
            while (photo_id := _next(s)) is not None:
                _step(s, payload, data, photo_id)
                before, left = left, _left(s)
                progress += (1 - progress) * max(0.0, before - left) / max(before, 1e-9)
                s.rollback()
                jobs.report(payload, progress)
                if time.monotonic() >= end:
                    break
            # in one transaction: videos that came before it are seen here, and `enqueue` after it
            # sees that the job is over
            s.rollback()
            if not jobs.complete(s, payload):
                s.rollback()
                raise jobs.JobLost("job_lost")
            if _next(s) is not None:
                s.rollback()
                raise jobs.Again
            s.commit()
    finally:
        engine.dispose()


def _failed(s: Session, payload: dict[str, Any]) -> None:
    """The process died in a step: go on. No step gets more than MAX_TRIES, so it ends; any other
    failure waits for a retry or the next start."""
    if s.scalar(_todo(Video.photo_id).where(Video.scan == "running", Video.tries > 0).limit(1)):
        enqueue(s)


jobs.HANDLERS[KIND] = video_scan
jobs.ON_FAIL[KIND] = _failed


# --- API --------------------------------------------------------------------------------------

router = APIRouter(
    prefix="/api/settings/video_faces", tags=["videos"], dependencies=[Depends(require_session)]
)


class EnabledIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class VideoFacesOut(BaseModel):
    enabled: bool
    default: bool  # off in low-memory mode


@router.get("")
def get_video_faces(db: Db) -> VideoFacesOut:
    return VideoFacesOut(enabled=wanted(db), default=not lowmem.active())


@router.put("")
def put_video_faces(body: EnabledIn, db: Db) -> VideoFacesOut:
    """Look for faces in videos that are imported from now on."""
    db.merge(Setting(key=SETTING, value={"enabled": body.enabled}))
    db.commit()
    return get_video_faces(db)
