"""Albums (m14): scan presets, bulk date and place, photo moves. The built-in Default album has
no row (`album_id IS NULL`, API id `default`): no presets, no bulk values, never renamed or
deleted, always the global settings."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import cleanup, photo_meta, photos, restore
from immascan_api.auth import require_session
from immascan_api.db import Db
from immascan_api.models import Album, Photo, Scan, Scanner
from immascan_api.photo_meta import DEFAULT_ALBUM, NO_DATE, DateIn, Format, PlaceIn

router = APIRouter(prefix="/api/albums", tags=["albums"], dependencies=[Depends(require_session)])

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class AlbumPresets(BaseModel):
    """Scan page defaults of the album; None falls through to the scanner preset, then the
    global settings. Checked by shape (a scan checks dpi and mode against the device)."""

    model_config = ConfigDict(extra="forbid")
    scanner_id: str | None = None
    dpi: Annotated[int, Field(ge=50, le=9600)] | None = None
    mode: Literal["color", "gray", "lineart"] | None = None
    auto_colour: bool | None = None
    colour_preset: restore.DefaultPreset | None = None  # None follows the global setting
    keep_tone: restore.KeepTone | None = None  # None follows the global setting
    auto_split: bool | None = None
    disc_colour: bool | None = None  # correct the colours of disc photos; None: off
    export_format: Format | None = None  # None: JPEG


class AlbumIn(photo_meta.MetaIn):
    """`date` and `place` are the bulk values (`place: null` clears); `description` is refused."""

    name: Name
    presets: AlbumPresets | None = None


class AlbumPatch(photo_meta.MetaIn):
    name: Name | None = None
    presets: AlbumPresets | None = None


class AlbumOut(BaseModel):
    id: str
    name: str | None  # None: the Default album, named by the UI
    builtin: bool
    presets: AlbumPresets
    date: DateIn
    place: PlaceIn | None
    photos: int


class MoveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[str] = Field(min_length=1, max_length=500)


def _album(db: Session, album_id: str) -> Album:
    if album_id == DEFAULT_ALBUM:
        raise HTTPException(409, "album_builtin")
    if (album := db.get(Album, album_id)) is None:
        raise HTTPException(404, "album_not_found")
    return album


def _check(db: Session, body: photo_meta.MetaIn, presets: AlbumPresets | None) -> None:
    if body.description is not None:
        raise HTTPException(422, "invalid_album")
    photo_meta.check(db, body)
    if presets and presets.scanner_id and db.get(Scanner, presets.scanner_id) is None:
        raise HTTPException(422, "scanner_not_found")


def _counts(db: Session) -> dict[str | None, int]:
    rows = db.execute(select(Photo.album_id, func.count()).group_by(Photo.album_id))
    return {a: n for a, n in rows}


def _out(album: Album | None, counts: dict[str | None, int]) -> AlbumOut:
    if album is None:
        return AlbumOut(
            id=DEFAULT_ALBUM, name=None, builtin=True, presets=AlbumPresets(),
            date=NO_DATE, place=None, photos=counts.get(None, 0),
        )  # fmt: skip
    return AlbumOut(
        id=album.id, name=album.name, builtin=False,
        presets=AlbumPresets.model_validate(album.presets or {}),
        date=photo_meta.date_of(album), place=photo_meta.place_of(album),
        photos=counts.get(album.id, 0),
    )  # fmt: skip


@router.get("")
def list_albums(db: Db) -> list[AlbumOut]:
    counts = _counts(db)
    rows = db.scalars(select(Album).order_by(Album.name, Album.id))
    return [_out(None, counts)] + [_out(a, counts) for a in rows]


@router.post("", status_code=201)
def create_album(body: AlbumIn, db: Db) -> AlbumOut:
    _check(db, body, body.presets)
    album = Album(name=body.name, presets=body.presets.model_dump() if body.presets else None)
    photo_meta.apply(album, body)
    db.add(album)
    db.commit()
    return _out(album, {})


@router.patch("/{album_id}")
def patch_album(album_id: str, body: AlbumPatch, db: Db) -> AlbumOut:
    """A changed bulk date or place reaches the album's photos that are not exported yet: values
    that came from the album follow it, empty fields fill, photo-entered values stay."""
    album = _album(db, album_id)
    _check(db, body, body.presets)
    if body.name is not None:
        album.name = body.name
    if body.presets is not None:
        album.presets = body.presets.model_dump()
    photo_meta.apply(album, body)
    if {"date", "place"} & body.model_fields_set:
        stmt = select(Photo).where(Photo.album_id == album.id, Photo.status != "exported")
        for p in db.scalars(stmt):
            photo_meta.album_fill(p, album)
    db.commit()
    return _out(album, _counts(db))


@router.delete("/{album_id}", status_code=204)
def delete_album(album_id: str, db: Db) -> None:
    """Its photos and scans go to Default; values the album gave its photos stay as theirs."""
    album = _album(db, album_id)
    db.execute(
        update(Photo)
        .where(Photo.album_id == album.id)
        .values(album_id=None, date_from_album=False, place_from_album=False)
    )
    db.execute(update(Scan).where(Scan.album_id == album.id).values(album_id=None))
    db.delete(album)
    db.commit()


@router.post("/{album_id}/photos")
def move_photos(album_id: str, body: MoveIn, db: Db) -> list[photos.PhotoOut]:
    """Move photos here, ready ones included; all or nothing (an unknown id is 404, an exported
    photo 409 `photo_exported`, one with an export still open 409 `photo_export_open`). Album
    values are swapped, photo-entered values stay; nothing is rendered or detected again."""
    target = None if album_id == DEFAULT_ALBUM else db.get(Album, album_id)
    if album_id != DEFAULT_ALBUM and target is None:
        raise HTTPException(404, "album_not_found")
    ids = list(dict.fromkeys(body.ids))
    rows = list(db.scalars(select(Photo).where(Photo.id.in_(ids))))
    if len(rows) != len(ids):
        raise HTTPException(404, "photo_not_found")
    if any(p.status == "exported" for p in rows):
        raise HTTPException(409, "photo_exported")
    if len(cleanup.settled(db, ids)) != len(ids):
        raise HTTPException(409, "photo_export_open")
    for p in rows:
        p.album_id = target.id if target else None
        photo_meta.album_fill(p, target)
    db.commit()
    return [photos.out(p) for p in rows]
