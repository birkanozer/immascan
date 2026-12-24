"""Split a scanned page into photos: preview, detection, master crops."""

import math
import os
import shutil
from pathlib import Path
from typing import Annotated, Any

import cv2
import numpy as np
import pyvips
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import (
    faces,
    imaging,
    jobs,
    ocr,
    ocr_debug,
    orientation,
    orientation_debug,
    photo_meta,
    restore,
    scans,
)
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine
from immascan_api.decode import PHOTO_PREVIEW_LONG_SIDE as PHOTO_PREVIEW_LONG_SIDE
from immascan_api.models import Album, Job, JobStatus, Photo, Scan

LOCKED = ("ready", "exported")  # re-splitting must never drop these
RECT_KEYS = ("cx", "cy", "w", "h", "angle")


def _job(payload: dict[str, Any], work: Any) -> None:
    data = Settings.from_env().data
    engine = make_engine(data / "immascan.db")
    try:
        with Session(engine) as s:
            if (scan := s.get(Scan, payload["scan_id"])) is None:
                raise jobs.JobError("scan_not_found")
            work(s, data, scan)
    finally:
        engine.dispose()


def scan_split(payload: dict[str, Any]) -> None:
    """Job: preview, detect, cut. Enqueue it after a scan is saved, and for re-detection: a
    detected print that overlaps an existing photo (IoU >= 0.8) keeps that photo's row, so its
    rotation fix (and metadata) survives."""

    def work(s: Session, data: Path, scan: Scan) -> None:
        preview = scans.preview_path(data / scan.path, scan.id)
        if not preview.exists():  # the import/scan job makes it; rebuilt only if it went missing
            scans.make_preview(data / scan.path, scan.id, scan.dpi)
        rgb = pyvips.Image.new_from_file(str(preview)).numpy()
        page = imaging.open_image(data / scan.path, access="random")
        scale = max(page.width, page.height) / max(rgb.shape[:2])  # page px per preview px
        rects = imaging.detect(rgb, imaging.page_dpi(page, scan.dpi) / scale, page)
        del rgb, page  # the decoded page: the cuts open it again
        scaled = [{k: v if k == "angle" else v * scale for k, v in r.items()} for r in rects]
        free = list(s.scalars(select(Photo).where(Photo.scan_id == scan.id)))
        for r in scaled:
            match = max(free, key=lambda p: _iou(p.rect, r), default=None)
            if match is not None and _iou(match.rect, r) >= 0.8:
                r["id"] = match.id
                free.remove(match)
        apply_rects(s, data, scan, scaled, payload)

    _job(payload, work)


def _iou(a: dict[str, Any], b: dict[str, Any]) -> float:
    """Rasterised on a ~512 px grid; intersectConvexConvex breaks on shared edges, which prints
    at the page edge have."""
    polys = [imaging.corners(a), imaging.corners(b)]
    lo = np.minimum(polys[0].min(0), polys[1].min(0))
    scale = 512 / max(1.0, float((np.maximum(polys[0].max(0), polys[1].max(0)) - lo).max()))
    masks = [np.zeros((520, 520), np.uint8) for _ in polys]
    for m, q in zip(masks, polys, strict=True):
        cv2.fillPoly(m, [np.round((q - lo) * scale * 8).astype(np.int32)], 1, shift=3)
    union = int((masks[0] | masks[1]).sum())
    return int((masks[0] & masks[1]).sum()) / max(1, union)


def scan_crop(payload: dict[str, Any]) -> None:
    """Job: cut the user's rects; rects with an `id` keep their photo row (and its metadata)."""
    _job(payload, lambda s, data, scan: apply_rects(s, data, scan, payload["rects"], payload))


def apply_rects(
    s: Session,
    data: Path,
    scan: Scan,
    rects: list[dict[str, Any]],
    job: dict[str, Any] | None = None,
) -> None:
    """Every new master and preview goes to a tmp file; only after the rows commit do they
    replace the old files, and only then do removed photos' rows and files go. A failure, or a
    run that lost its job (`job`: the handler's payload), leaves the old state (tmp files and
    this run's new folders are removed)."""
    page = imaging.open_image(data / scan.path, access="random")
    old = {p.id: p for p in s.scalars(select(Photo).where(Photo.scan_id == scan.id))}
    gone = set(old) - {r.get("id") for r in rects}
    if any(old[i].status in LOCKED for i in gone):
        raise jobs.JobError("scan_locked")
    staged: list[tuple[Path, Path]] = []  # tmp -> final
    created: list[Path] = []
    crops: list[str] = []  # face crops of photos that are cut again or gone
    cut: list[str] = []  # photos with a new master: rendered and searched for faces again
    # read per job: a change in Settings applies without a restart
    model, decided_by = orientation.decide(s, Settings.from_env().orientation)
    debug = orientation_debug.enabled(s)
    logged: list[str] = []  # photos with a debug log row: the other model scores after the commit
    try:
        for index, r in enumerate(rects):
            rect = {k: float(r[k]) for k in RECT_KEYS}
            photo = old.get(r.get("id") or "")
            if photo is not None and photo.rect == rect and (data / photo.master_path).is_file():
                photo.index = index  # unchanged: no second decode and cut of the page
                continue
            new = photo is None
            if photo is None:
                photo = Photo(
                    scan_id=scan.id, index=index, rect=rect, master_path="", album_id=scan.album_id
                )
                photo_meta.album_fill(photo, s.get(Album, scan.album_id) if scan.album_id else None)
                if (colour := restore.default_colour(s, scan)) is not None:
                    photo.colour = colour  # (None stays unset: SQL NULL, the render decides)
                s.add(photo)
                s.flush()  # assigns the id
            else:
                crops += faces.drop_boxes(s, photo.id)  # the old boxes sit on the old picture
                photo.rejected_boxes = None  # as do the deleted ones
            cut.append(photo.id)
            folder = data / "photos" / photo.id
            if new:
                created.append(folder)
            folder.mkdir(parents=True, exist_ok=True)
            master, preview = folder / "master.tmp.tif", folder / "preview.tmp.jpg"
            staged += [(master, folder / "master.tif"), (preview, folder / "preview.jpg")]
            imaging.cut(page, rect, master)
            thumb = pyvips.Image.thumbnail(
                str(master), PHOTO_PREVIEW_LONG_SIDE, no_rotate=True, size="down"
            )
            thumb.colourspace("srgb").jpegsave(str(preview), Q=90)
            if new:  # a re-cut photo keeps the rotation the user may have fixed
                bgr = pyvips.Image.new_from_file(str(preview)).numpy()[..., ::-1]
                detail: dict[str, Any] | None = {} if debug else None
                photo.rotation, photo.orientation_unsure = imaging.orient(
                    bgr, model=model, detail=detail
                )
                if detail is not None:
                    orientation_debug.record(s, photo, scan, page, model, decided_by, detail)
                    logged.append(photo.id)
            photo.index, photo.rect, photo.deskew_deg = index, rect, rect["angle"]
            photo.master_path = f"photos/{photo.id}/master.tif"
            photo.status = "review"  # a new crop is a new picture: it needs a look again
            # the render and the dust mask (master px) belong to the old master
            photo.render_path, photo.dust = None, restore.default_dust(s)
            photo.printed = None  # the old master's text, in the same commit as the new cut
        for i in gone:
            crops += faces.drop_boxes(s, i)
            s.delete(old[i])
        scan.status = "split"
        if not jobs.owns(s, job or {}):  # re-queued meanwhile: another run cuts this scan
            raise jobs.JobLost("job_lost")
        s.commit()
    except BaseException:
        s.rollback()
        for tmp, _ in staged:
            tmp.unlink(missing_ok=True)
        for folder in created:
            shutil.rmtree(folder, ignore_errors=True)
        raise
    for tmp, final in staged:
        os.replace(tmp, final)
    for i in gone:
        shutil.rmtree(data / "photos" / i, ignore_errors=True)
    faces.unlink_crops(data, crops)
    for i in cut:  # the masters are in place now, so a job may read them
        photo = s.get_one(Photo, i)
        restore.mask_path(data, photo).unlink(missing_ok=True)
        shutil.rmtree(restore.versions_dir(data, i), ignore_errors=True)  # of the old master
        if photo.dust:  # auto dust: queued first, its render folds into the one below
            restore.enqueue_dust(s, photo)
        restore.enqueue_render(s, photo)  # before faces: they read the render, not rebuild it
        faces.enqueue_detect(s, i)
        ocr.enqueue(s, photo)  # claimed last (jobs.LOW): a hint can wait
    s.commit()
    # shortcut: recut commits on its own and a failure is only logged, so an old row may stay
    # pending; accept, it is the debug log, upgrade if the pending count matters
    ocr_debug.recut(s, cut)  # the old masters' hints
    for i in logged:  # its jobs are queued: the debug log's extra model holds nothing up
        orientation_debug.score_rest(s, data, i)


jobs.HANDLERS |= {"scan_split": scan_split, "scan_crop": scan_crop}

router = APIRouter(prefix="/api/scans", tags=["split"], dependencies=[Depends(require_session)])


def _scan(db: Session, scan_id: str) -> Scan:
    if (scan := db.get(Scan, scan_id)) is None:
        raise HTTPException(404, "scan_not_found")
    return scan


def _busy(db: Session, scan_id: str) -> bool:
    """A split or crop job is waiting or running for the scan."""
    return (
        db.scalar(
            select(Job.id).where(
                Job.kind.in_(("scan_split", "scan_crop")),
                Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
                Job.payload["scan_id"].as_string() == scan_id,
            )
        )
        is not None
    )


def _enqueue(db: Session, kind: str, payload: dict[str, Any]) -> jobs.JobOut:
    # two jobs on one scan would race on its photo rows and files (IMMASCAN_WORKERS > 1)
    if _busy(db, payload["scan_id"]):
        raise HTTPException(409, "scan_busy")
    job = Job(kind=kind, payload=payload)
    db.add(job)
    db.commit()
    return jobs.JobOut.model_validate(job)


Num = Annotated[float, Field(allow_inf_nan=False)]


class RectIn(BaseModel):
    id: str | None = None
    cx: Num
    cy: Num
    w: Annotated[float, Field(allow_inf_nan=False, ge=8)]
    h: Annotated[float, Field(allow_inf_nan=False, ge=8)]
    angle: Annotated[float, Field(allow_inf_nan=False, ge=-180, le=180)]


class RectOut(RectIn):
    id: str | None


class RectsIn(BaseModel):
    rects: list[RectIn] = Field(max_length=64)


class RectsOut(BaseModel):
    width: int
    height: int
    rects: list[RectOut]
    busy: bool  # the boxes are about to change: a split or crop job has not finished


@router.get("/{scan_id}/rects")
def get_rects(scan_id: str, db: Db) -> RectsOut:
    scan = _scan(db, scan_id)
    photos = db.scalars(select(Photo).where(Photo.scan_id == scan.id).order_by(Photo.index))
    return RectsOut(
        width=scan.width,
        height=scan.height,
        rects=[RectOut(id=p.id, **p.rect) for p in photos],
        busy=_busy(db, scan.id),
    )


def _locked(db: Session, scan: Scan, keep: set[str | None]) -> bool:
    photos = db.scalars(select(Photo).where(Photo.scan_id == scan.id, Photo.status.in_(LOCKED)))
    return any(p.id not in keep for p in photos)


@router.post("/{scan_id}/detect", status_code=202)
def detect(scan_id: str, db: Db) -> jobs.JobOut:
    scan = _scan(db, scan_id)
    if _locked(db, scan, set()):
        raise HTTPException(409, "scan_locked")
    return _enqueue(db, "scan_split", {"scan_id": scan.id})


@router.put("/{scan_id}/rects", status_code=202)
def put_rects(scan_id: str, body: RectsIn, db: Db) -> jobs.JobOut:
    scan = _scan(db, scan_id)
    own = set(db.scalars(select(Photo.id).where(Photo.scan_id == scan.id)))
    ids = [r.id for r in body.rects if r.id is not None]
    if len(ids) != len(set(ids)) or not set(ids) <= own:
        raise HTTPException(422, "unknown_photo")
    diagonal, area = math.hypot(scan.width, scan.height), scan.width * scan.height
    for r in body.rects:
        on_page = 0 <= r.cx <= scan.width and 0 <= r.cy <= scan.height
        if not on_page or max(r.w, r.h) > diagonal or r.w * r.h > area:  # no disk-filling masters
            raise HTTPException(422, "rect_out_of_bounds")
    if _locked(db, scan, set(ids)):
        raise HTTPException(409, "scan_locked")
    return _enqueue(db, "scan_crop", {"scan_id": scan.id, **body.model_dump()})
