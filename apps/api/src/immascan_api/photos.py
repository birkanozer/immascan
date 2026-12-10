"""Photos cut from scans: list, orientation fixes, metadata edits, images."""

from typing import Annotated, Literal

import pyvips
from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import faces, imaging, photo_meta
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db
from immascan_api.models import Photo
from immascan_api.photo_meta import BatchIn, MetaIn, MetaOut

router = APIRouter(prefix="/api/photos", tags=["photos"], dependencies=[Depends(require_session)])
Status = Literal["processing", "review", "ready", "exported"]


class PhotoOut(MetaOut):
    id: str
    scan_id: str
    index: int
    rotation: int
    orientation_unsure: bool
    deskew_deg: float
    status: str
    updated_at: str


def out(p: Photo) -> PhotoOut:
    return PhotoOut(
        id=p.id,
        scan_id=p.scan_id,
        index=p.index,
        rotation=p.rotation,
        orientation_unsure=p.orientation_unsure,
        deskew_deg=p.deskew_deg,
        status=p.status,
        updated_at=p.updated_at,
        **dict(photo_meta.meta_out(p)),
    )


class PhotoPage(BaseModel):
    items: list[PhotoOut]
    next_cursor: str | None


@router.get("")
def list_photos(
    db: Db,
    status: Status | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    cursor: str | None = None,
) -> PhotoPage:
    """Oldest first (scan order, UUIDv7 ids); `cursor` is the last id seen."""
    stmt = select(Photo).order_by(Photo.id).limit(limit + 1)
    if status:
        stmt = stmt.where(Photo.status == status)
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


class PhotoPatch(MetaIn):
    """Rotation plus the metadata fields; any other field is a 422."""

    rotation: Literal[0, 90, 180, 270] | None = None


@router.patch("/{photo_id}")
def patch_photo(photo_id: str, body: PhotoPatch, db: Db) -> PhotoOut:
    photo_meta.check(db, body)
    photo = _get(db, photo_id)
    if body.rotation is not None:  # the user has decided, so the automatic guess no longer matters
        if turned := (body.rotation - photo.rotation) % 360:
            faces.turn_boxes(db, photo.id, turned)
        photo.rotation, photo.orientation_unsure = body.rotation, False
    photo_meta.apply(photo, body)
    db.commit()
    return out(photo)


@router.patch("")
def patch_photos(body: BatchIn, db: Db) -> list[PhotoOut]:
    """Metadata for several photos at once; all or nothing: one unknown id changes no photo."""
    photo_meta.check(db, body)
    ids = list(dict.fromkeys(body.ids))
    photos = list(db.scalars(select(Photo).where(Photo.id.in_(ids))))
    if len(photos) != len(ids):
        raise HTTPException(404, "photo_not_found")
    for p in photos:
        photo_meta.apply(p, body)
    db.commit()
    return [out(p) for p in photos]


@router.get("/{photo_id}/image")
def get_image(
    photo_id: str, db: Db, variant: Literal["original", "render", "preview"] = "preview"
) -> Response:
    """JPEG, rotation applied. `preview` and `original` are screen-sized (identical until colour
    and dust processing exist); `render` is full resolution, made on request."""
    photo = _get(db, photo_id)
    data = Settings.from_env().data
    if variant == "render":
        img = imaging.render(data, photo)
    else:
        img = pyvips.Image.new_from_file(str(data / "photos" / photo.id / "preview.jpg"))
        img = img.rot(f"d{photo.rotation}") if photo.rotation else img
    body = img.colourspace("srgb").jpegsave_buffer(Q=90)
    return Response(body, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})
