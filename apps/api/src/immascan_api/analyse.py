"""The `photo_analyse` job (m36): hashes, vector, duplicates, faces and the sideways check of disc
photos, and the render of those whose album corrects colours. One job for all of them, in slices:
a disc brings thousands, and a job for each would hold up everything else.

`photo_originals.analysed` says how far a photo is: WORKING is committed before it is decoded, so a
run that finds it knows that the one before died there. That may have been a restart or a power
cut, so the photo gets one more try (STRUCK); the second death on it leaves it out (CRASHED). That
holds only while one run works at a time (`_ahead`)."""

import itertools
import logging
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import numpy as np
import pyvips
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from immascan_api import disc_store, faces, imaging, jobs, lowmem, restore
from immascan_api.config import Settings
from immascan_api.db import make_engine
from immascan_api.models import ExportHash, Job, JobStatus, Photo, PhotoOriginal

log = logging.getLogger(__name__)
KIND = "photo_analyse"
# photo_originals.analysed: one of these ...
WAITING, WORKING, DONE, CRASHED = range(4)
# ... plus, on the way to DONE: its faces were looked for before (never again: the user may have
# moved or deleted what was found), a run died on it
SEARCHED, STRUCK = 4, 8
DISK_FREE = 64 << 20  # with less than this, a failed photo is the disk's fault


def phase(analysed: int) -> int:
    return analysed & 3


def enqueue(s: Session) -> None:
    """Queue the job unless one is waiting or running (it looks for new photos before it ends).
    Call it once the photos are written; the caller commits."""
    s.flush()
    open_ = select(Job.id).where(
        Job.kind == KIND, Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING))
    )
    if s.scalar(open_.limit(1)) is None:
        s.add(Job(kind=KIND, payload={}))
        s.flush()


def again(s: Session, photo_ids: Iterable[str]) -> None:
    """At start: analyse these disc photos once more (ids of others and of videos are ignored, and
    a photo that crashed the job is not tried again), and go on with those still waiting."""
    for ids in itertools.batched(photo_ids, 500, strict=False):
        s.execute(
            update(PhotoOriginal)
            .where(
                PhotoOriginal.photo_id.in_(
                    select(Photo.id).where(Photo.id.in_(ids), Photo.media == "photo")
                ),
                PhotoOriginal.analysed == DONE,
            )
            .values(analysed=WAITING | SEARCHED)
        )
    if _next(s) or s.scalar(_working().limit(1)):
        enqueue(s)


def _in(phase_: int) -> Any:
    return PhotoOriginal.analysed.bitwise_and(3) == phase_


def _working() -> Any:
    return select(PhotoOriginal).where(_in(WORKING))


def _todo(*what: Any) -> Any:
    """An exported photo is not looked at any more: its export took the hashes."""
    return (
        select(*what)
        .select_from(PhotoOriginal)
        .join(Photo, Photo.id == PhotoOriginal.photo_id)
        .where(_in(WAITING), Photo.status != "exported")
    )


def _next(s: Session) -> str | None:
    found: str | None = s.scalar(
        _todo(PhotoOriginal.photo_id).order_by(PhotoOriginal.photo_id).limit(1)
    )
    return found


def _mark(s: Session, photo_id: str, to: int) -> None:
    """Move the photo to another phase. What else is known of it stays until it is DONE."""
    known = PhotoOriginal.analysed.bitwise_and(SEARCHED if to == CRASHED else SEARCHED | STRUCK)
    s.execute(
        update(PhotoOriginal)
        .where(PhotoOriginal.photo_id == photo_id)
        .values(analysed=DONE if to == DONE else known.bitwise_or(to))
        .execution_options(synchronize_session=False)
    )


def _own(s: Session, payload: dict[str, Any]) -> None:
    """Takes the write lock."""
    if not jobs.owns(s, payload):
        s.rollback()
        raise jobs.JobLost("job_lost")


def _ahead(s: Session, payload: dict[str, Any]) -> bool:
    """An older job of this kind is open: it does the work, and this one has nothing to add."""
    if (job := payload.get("_job")) is None:
        return False
    older = select(Job.id).where(
        Job.kind == KIND,
        Job.id < job[0],
        Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
    )
    return s.scalar(older.limit(1)) is not None


def _second_chance(s: Session) -> None:
    """See to the photos on which a run died."""
    for original in s.scalars(_working()).all():
        if original.analysed & STRUCK:
            log.warning("photo %s stopped its analysis twice: left out", original.photo_id)
            _give_up(s, original.photo_id)
        else:
            original.analysed = WAITING | STRUCK | (original.analysed & SEARCHED)


def _give_up(s: Session, photo_id: str) -> None:
    """The photo cannot be analysed: it stays as it came, also when its album wanted a render."""
    _mark(s, photo_id, CRASHED)
    if (photo := s.get(Photo, photo_id)) is not None and photo.colour is None:
        photo.colour = restore.ColourOut(enabled=False).model_dump()


def _sideways(data: Path, photo: Photo) -> bool:
    """The classifier is sure that the photo lies on its side. Only for a file without an EXIF turn
    (the camera knew better) that nobody has looked at or turned yet."""
    if photo.phash is not None or photo.rotation or not photo.original:
        return False
    if photo.original.orientation != 1:
        return False
    preview = pyvips.Image.new_from_file(str(data / "photos" / photo.id / "preview.jpg"))
    probs = imaging.orientation_probs(np.ascontiguousarray(preview.numpy()[..., ::-1]), "v1")
    return (
        probs is not None
        and int(probs.argmax()) in (1, 3)  # quarter turns; upside down is where it errs most
        and float(probs.max()) >= imaging.ORIENT_SURE
    )


def _analyse(s: Session, data: Path, photo: Photo, others: restore.Others) -> bool:
    """Everything about one photo; the caller commits. False (rolled back) when it was changed or
    deleted meanwhile. Nothing is written before the last picture is decoded and the last face
    has its vector: nobody waits for the write lock during that."""
    assert photo.original
    searched = photo.original.analysed & SEARCHED
    if photo.colour is None:  # its album corrects colours: the pick is stored with the render
        set_committed_value(photo, "colour", restore.pick_colour(s, data, photo))
    look = restore.make_look(data, photo)
    lean = lowmem.active()
    if lean:  # the four models here take 50 to 100 MB each
        lowmem.release()
    sideways = _sideways(data, photo)
    if lean:
        lowmem.release()
    found: list[faces.Found] = []
    if not searched:
        made = look.made
        shown = pyvips.Image.new_from_file(str(made)) if made else faces.oriented(data, photo)
        seen = faces.detect(shown)
        del shown
        if lean:
            lowmem.release()
        found = faces.with_vectors(s, photo, seen)
        if lean:
            lowmem.release()
    if not restore.keep_look(s, data, photo, look, others):
        return False
    while photo.duplicate_of and not (
        s.get(Photo, photo.duplicate_of) or s.get(ExportHash, photo.duplicate_of)
    ):  # deleted since `others` was read
        others.drop(photo.duplicate_of)
        photo.duplicate_of, photo.duplicate_level, photo.duplicate_reason = others.closest(
            photo, look.turns, look.hash_turns
        )
    if sideways:
        photo.orientation_unsure = True
    faces.add_found(s, data, photo, found)
    return True


def _advance(
    s: Session, payload: dict[str, Any], photo_id: str, analysed: int, end: float
) -> str | None:
    """Commit the photo's state together with the mark of the next one, which is returned; None at
    the end of the slice or of the work."""
    _own(s, payload)
    _mark(s, photo_id, analysed)
    following = _next(s) if time.monotonic() < end else None
    if following is not None:
        _mark(s, following, WORKING)
    s.commit()
    return following


def _step(
    s: Session,
    data: Path,
    payload: dict[str, Any],
    photo_id: str,
    others: restore.Others,
    end: float,
) -> str | None:
    """Analyse one photo and move on to the next one (`_advance`)."""
    try:
        s.expire_all()
        photo = s.get(Photo, photo_id)
        if photo is None or not _analyse(s, data, photo, others):  # deleted, or to do once more
            return _advance(s, payload, photo_id, WAITING, end)
        others.add(photo)
        return _advance(s, payload, photo_id, DONE, end)
    except jobs.JobLost:
        raise
    except Exception as e:
        s.rollback()
        ours = isinstance(e, OSError | SQLAlchemyError) and not isinstance(e, FileNotFoundError)
        if ours or disc_store.free(data) < DISK_FREE:
            # not the photo's fault: the job fails, and a retry goes on with this photo
            _mark(s, photo_id, WAITING)
            s.commit()
            raise
        log.warning("analysing photo %s failed: %s", photo_id, type(e).__name__)
        _give_up(s, photo_id)
        return _advance(s, payload, photo_id, CRASHED, end)


def _finish(s: Session, payload: dict[str, Any]) -> bool:
    """End the job if no photo waits. In one transaction: photos imported before it are seen here,
    and `enqueue` after it sees that the job is over."""
    if not jobs.complete(s, payload):
        s.rollback()
        raise jobs.JobLost("job_lost")
    if _next(s) is not None:
        s.rollback()
        return False
    s.commit()
    return True


def photo_analyse(payload: dict[str, Any]) -> None:
    """Job: analyse the waiting disc photos for a slice, one commit per photo."""
    data = Settings.from_env().data
    engine = make_engine(data / "immascan.db")
    try:
        with Session(engine) as s:
            _own(s, payload)
            if _ahead(s, payload):
                jobs.complete(s, payload)
                s.commit()
                return
            _second_chance(s)
            s.commit()
            # before a photo is marked: an error here is not the photo's fault
            others = restore.Others(s) if _next(s) else None
            _own(s, payload)
            left = s.scalar(_todo(func.count()))
            if (current := _next(s) if others else None) is not None:
                _mark(s, current, WORKING)
            job = s.get(Job, payload["_job"][0]) if "_job" in payload else None
            progress = job.progress if job else 0.0
            s.commit()
            if others:
                end = time.monotonic() + jobs.SLICE_SECONDS
                while current is not None:
                    current = _step(s, data, payload, current, others, end)
                    progress += (1 - progress) / max(left, 1)  # an even share of what was left
                    left -= 1
                    jobs.report(payload, progress)
            if s.info.get("runner_key_missing") and _next(s) is None:
                raise jobs.JobError("runner_key_missing")  # as photo_faces: the vectors wait
            if not _finish(s, payload):
                raise jobs.Again
    finally:
        engine.dispose()


def _failed(s: Session, payload: dict[str, Any]) -> None:
    """The worker died on a photo: go on. No photo gets more than two rounds, so it ends; any
    other failure waits for a retry or the next start."""
    if s.scalar(_working().limit(1)) is not None:
        enqueue(s)


jobs.HANDLERS[KIND] = photo_analyse
jobs.ON_FAIL[KIND] = _failed
