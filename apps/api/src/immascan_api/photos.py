"""Photos cut from scans: list, orientation fixes, metadata edits, images."""

from typing import Annotated, Literal

import pyvips
from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import (
    cleanup,
    faces,
    jobs,
    ocr_debug,
    orientation_debug,
    photo_meta,
    restore,
    split,
    videos,
)
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, now
from immascan_api.models import Job, JobStatus, KnownFile, Photo, PhotoOriginal
from immascan_api.photo_meta import BatchIn, DateIn, MetaOut, PhotoMetaIn

router = APIRouter(prefix="/api/photos", tags=["photos"], dependencies=[Depends(require_session)])
Status = Literal["processing", "review", "ready", "exported"]


class PrintedOut(BaseModel):
    lines: list[str]
    date: DateIn | None  # the date hint parsed from `date_line`
    date_line: str | None


class OriginalOut(BaseModel):
    """The file a disc photo came as, and what its tags said."""

    name: str
    disc_id: str | None  # null: the disc was deleted
    format: str
    taken_at: str | None
    file_date: str | None
    camera: str | None
    lat: float | None
    lon: float | None
    doubtful: bool  # the camera's clock was probably wrong
    hint: bool  # date and place are offered: not applied or dismissed yet
    damaged: bool  # partly recovered
    carved: bool  # found without a file name


class PhotoOut(MetaOut):
    id: str
    media: str  # photo or video
    scan_id: str | None  # null: a photo from a disc
    index: int
    rotation: int
    orientation_unsure: bool
    deskew_deg: float
    rect: dict[str, float]
    status: str
    updated_at: str
    colour: restore.ColourOut
    dust: restore.DustOut
    # a render matches the settings (an untouched disc photo needs none); until then `preview` is
    # the master
    rendered: bool
    duplicate_of: str | None
    duplicate_level: str | None
    duplicate_reason: str | None  # hash, embedding or both
    printed: PrintedOut | None  # text on the print's border (m30): a hint, never applied here
    printed_pending: bool  # the border is still to be read: Review keeps polling
    original: OriginalOut | None  # null: cut from a scan
    video: videos.VideoOut | None  # null: a photo


def _original(o: PhotoOriginal) -> OriginalOut:
    return OriginalOut(
        name=o.path.rpartition("/")[2],
        disc_id=o.disc_id,
        format=o.format,
        taken_at=o.taken_at,
        file_date=o.file_date,
        camera=o.camera,
        lat=o.lat,
        lon=o.lon,
        doubtful=o.doubtful,
        hint=o.hint_open,
        damaged=o.damaged_bytes > 0,
        carved=o.carved,
    )


def out(p: Photo) -> PhotoOut:
    return PhotoOut(
        id=p.id,
        media=p.media,
        scan_id=p.scan_id,
        index=p.index,
        rotation=p.rotation,
        orientation_unsure=p.orientation_unsure,
        deskew_deg=p.deskew_deg,
        rect=p.rect or {},
        status=p.status,
        updated_at=p.updated_at,
        # colour not decided yet (first render pending) shows as off
        colour=restore.ColourOut.model_validate(p.colour or {"enabled": False}),
        dust=restore.DustOut.model_validate(p.dust or {}),
        rendered=p.render_path is not None or restore.untouched(p),
        duplicate_of=p.duplicate_of,
        duplicate_level=p.duplicate_level,
        duplicate_reason=p.duplicate_reason,
        printed=PrintedOut.model_validate(p.printed) if p.printed else None,
        printed_pending=p.printed_pending,
        original=_original(p.original) if p.original else None,
        video=videos.out(p),
        **dict(photo_meta.meta_out(p)),
    )


class PhotoPage(BaseModel):
    items: list[PhotoOut]
    next_cursor: str | None


@router.get("")
def list_photos(
    db: Db,
    status: Annotated[list[Status] | None, Query()] = None,
    album: str | None = None,
    disc: str | None = None,
    unsure: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    cursor: str | None = None,
) -> PhotoPage:
    """Oldest first (scan order, UUIDv7 ids); `cursor` is the last id seen. `status` may repeat;
    `album` is an album id or `default`; `disc` a disc's id; `unsure`: only those that may be
    turned wrongly."""
    stmt = select(Photo).order_by(Photo.id).limit(limit + 1)
    if status:
        stmt = stmt.where(Photo.status.in_(status))
    if album is not None:
        stmt = stmt.where(
            Photo.album_id.is_(None)
            if album == photo_meta.DEFAULT_ALBUM
            else Photo.album_id == album
        )
    if disc is not None:
        stmt = stmt.where(
            Photo.id.in_(select(PhotoOriginal.photo_id).where(PhotoOriginal.disc_id == disc))
        )
    if unsure:
        stmt = stmt.where(Photo.orientation_unsure)
    if cursor:
        stmt = stmt.where(Photo.id > cursor)
    rows = list(db.scalars(stmt))
    page = rows[:limit]
    return PhotoPage(
        items=[out(p) for p in page],
        next_cursor=page[-1].id if len(rows) > limit else None,
    )


def _get(db: Session, photo_id: str) -> Photo:
    if (photo := db.get(Photo, photo_id)) is None:
        raise HTTPException(404, "photo_not_found")
    return photo


@router.get("/{photo_id}")
def get_photo(photo_id: str, db: Db) -> PhotoOut:
    return out(_get(db, photo_id))


class PhotoPatch(PhotoMetaIn):
    """Rotation plus the metadata fields; any other field is a 422."""

    rotation: Literal[0, 90, 180, 270] | None = None
    status: Literal["review", "ready"] | None = None  # the user's call: never out of exported
    colour: restore.ColourOut | None = None  # its `pick` is ignored: the stored one stays
    dust: restore.DustIn | None = None
    printed_dismissed: Literal[True] | None = None  # drops the printed-text hint


@router.patch("/{photo_id}")
def patch_photo(photo_id: str, body: PhotoPatch, db: Db) -> PhotoOut:
    photo_meta.check(db, body)
    photo = _get(db, photo_id)
    if {"rotation", "colour", "dust"} & body.model_fields_set:
        photo_meta.no_video(photo)
    _check_status(photo, body.status)
    turned = 0
    if body.rotation is not None:  # the user has decided, so the automatic guess no longer matters
        turned = (body.rotation - photo.rotation) % 360
        photo.rotation, photo.orientation_unsure = body.rotation, False
    if body.colour is not None:
        pick = (photo.colour or {}).get("pick")
        colour = restore.with_tone(db, photo, body.colour)
        photo.colour = colour.model_dump() | {"pick": pick}
    if body.dust is not None:
        old = restore.DustOut.model_validate(photo.dust or {})
        if body.dust.approved and not old.approved and not old.mask:  # only a new approval
            raise HTTPException(409, "dustmask_not_found")  # FR-14: approve what was seen
        restore.set_dust(photo, **body.dust.model_dump())
        if body.dust.enabled and not restore.DustOut.model_validate(photo.dust).mask:
            restore.enqueue_dust(db, photo)
    if {"rotation", "colour", "dust"} & body.model_fields_set:
        # colour and dust keep the geometry, so face boxes stay; queued before the face job
        # so that one reads the render instead of building it a second time
        restore.enqueue_render(db, photo)
    if turned:
        faces.turn_boxes(db, photo.id, turned)
    if body.printed_dismissed:
        photo.printed = None
    photo_meta.apply_photo(db, photo, body)
    photo.status = body.status or photo.status
    orientation_debug.settle(db, [photo], turned=body.rotation is not None)
    db.commit()
    if body.date or body.date_from_album:
        ocr_debug.settle(db, [photo], "date")
    if body.printed_dismissed:
        ocr_debug.settle(db, [photo], "dismissed")
    if body.status:
        ocr_debug.settle(db, [photo], "done")
    return out(photo)


class PhotosPatch(BatchIn):
    status: Literal["review", "ready"] | None = None


def _check_status(photo: Photo, status: str | None) -> None:
    """Review <-> ready is the user's call and never waits for a date, place or names; but an
    exported photo stays exported, and only a cut photo (its master exists) can be ready."""
    if status is None or status == photo.status:
        return
    if photo.status == "exported":
        raise HTTPException(409, "photo_exported")
    master = Settings.from_env().data / photo.master_path if photo.master_path else None
    if status == "ready" and not (master and master.is_file()):
        raise HTTPException(409, "photo_not_cut")


@router.patch("")
def patch_photos(body: PhotosPatch, db: Db) -> list[PhotoOut]:
    """Metadata (and review/ready) for several photos at once; all or nothing: one unknown id,
    or one photo that cannot take the status, changes no photo."""
    photo_meta.check(db, body)
    ids = list(dict.fromkeys(body.ids))
    photos = list(db.scalars(select(Photo).where(Photo.id.in_(ids))))
    if len(photos) != len(ids):
        raise HTTPException(404, "photo_not_found")
    for p in photos:
        _check_status(p, body.status)
    for p in photos:
        photo_meta.apply_photo(db, p, body)
        p.status = body.status or p.status
    orientation_debug.settle(db, photos)
    db.commit()
    if body.date or body.date_from_album:
        ocr_debug.settle(db, photos, "date")
    if body.status:
        ocr_debug.settle(db, photos, "done")
    return [out(p) for p in photos]


def _delete(db: Session, ids: list[str]) -> None:
    """All or nothing. Rows and files go as in cleanup (named face samples stay); the raw scan
    goes with its last photo unless a deleted photo was never cut. Queued jobs of the deleted
    photos are cancelled; running jobs and scan re-cuts still refuse the delete."""
    ids = list(dict.fromkeys(ids))
    rows = list(db.scalars(select(Photo).where(Photo.id.in_(ids))))
    if len(rows) != len(ids):
        raise HTTPException(404, "photo_not_found")
    # running render, dust or face jobs, and queued/running split or crop jobs, may still write;
    # a running border read (jobs.LOW) does not hold a delete up: it drops its result
    running = select(Job.id).where(
        Job.status == JobStatus.RUNNING,
        Job.kind.not_in(jobs.LOW),
        Job.payload["photo_id"].as_string().in_(ids),
    )
    recut = any(split._busy(db, scan_id) for scan_id in {p.scan_id for p in rows if p.scan_id})
    if any(p.status == "processing" for p in rows) or db.scalar(running) is not None or recut:
        raise HTTPException(409, "photo_processing")
    if len(cleanup.settled(db, ids)) != len(ids):
        raise HTTPException(409, "photo_export_open")
    # cancel queued jobs in the same transaction as clear_photos, then check running again under
    # the write lock so a job claimed right before this cannot slip past
    jobs.cancel_queued(db, ids)
    if db.scalar(running) is not None:
        db.rollback()
        raise HTTPException(409, "photo_processing")
    # a file the user threw out does not come back from the next disc; an exported one stays that
    if files := {p.original.sha256 for p in rows if p.original}:
        db.execute(
            insert(KnownFile)
            .values([{"sha256": f, "why": "deleted", "at": now()} for f in files])
            .on_conflict_do_nothing()
        )
    # shortcut: a job queued in between can still find its photo gone (its handler returns
    # quietly); upgrade if more than one user
    cleanup.clear_photos(db, Settings.from_env().data, ids, any_status=True)


@router.delete("/{photo_id}", status_code=204)
def delete_photo(photo_id: str, db: Db) -> None:
    _delete(db, [photo_id])


class DeleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[str] = Field(min_length=1, max_length=500)


@router.post("/delete", status_code=204)
def delete_photos(body: DeleteIn, db: Db) -> None:
    _delete(db, body.ids)


@router.get("/{photo_id}/image")
def get_image(
    photo_id: str, db: Db, variant: Literal["original", "render", "preview"] = "preview"
) -> Response:
    """JPEG, rotation applied. `original` is the master, `preview` the processed photo (the
    master until the render job is done), both screen-sized; `render` is the full-resolution
    render file as stored, 409 `render_pending` until a render for the current settings exists.
    The `render` of an untouched disc photo is its file, which browsers turn by its EXIF; when it
    cannot be shown that way (a TIFF, a further turn), its preview."""
    photo = _get(db, photo_id)
    data = Settings.from_env().data
    file, untouched = photo.original, restore.untouched(photo)
    if untouched and file and not photo.rotation:
        # not every browser turns a PNG
        whole = file.format == "jpeg" or (file.format == "png" and file.orientation == 1)
        if variant == "render" and whole:
            return FileResponse(
                data / photo.master_path,
                media_type=f"image/{file.format}",
                headers={
                    "Cache-Control": "private, max-age=31536000",
                    "X-Content-Type-Options": "nosniff",
                },
            )
        return FileResponse(
            data / "photos" / photo.id / "preview.jpg",
            media_type="image/jpeg",
            headers={"Cache-Control": "no-cache"},
        )
    if variant == "render" and not untouched:
        # the stored render (a rotated JPEG), never the pipeline run inside a request
        path = data / (photo.render_path or "")
        if not photo.render_path or not path.is_file():
            raise HTTPException(409, "render_pending")
        # the client's URL names the render (photo version), so it can be cached for good
        return FileResponse(
            path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=31536000"}
        )
    elif variant == "preview" and photo.render_path:
        long_side = split.PHOTO_PREVIEW_LONG_SIDE
        img = pyvips.Image.thumbnail(str(data / photo.render_path), long_side, size="down")
    else:
        img = pyvips.Image.new_from_file(str(data / "photos" / photo.id / "preview.jpg"))
        img = img.rot(f"d{photo.rotation}") if photo.rotation else img
    body = img.colourspace("srgb").jpegsave_buffer(Q=90)
    return Response(body, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})
