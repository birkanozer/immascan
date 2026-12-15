"""Metadata fields of a photo (date, place, description): request and response models plus the
check/apply helpers. The routes are in photos.py, whose PATCH models reject every field they do
not know, so a client never believes an ignored change was saved."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.exceptions import HTTPException

from immascan_api import dates
from immascan_api.db import Db
from immascan_api.models import Album, Photo, Place

DEFAULT_ALBUM = "default"  # the API's id for the built-in Default album (album_id IS NULL)

Lat = Annotated[float, Field(ge=-90, le=90)]
Lon = Annotated[float, Field(ge=-180, le=180)]


class DateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["exact", "month", "year", "season", "decade", "range", "none"]
    from_: str | None = Field(None, alias="from", max_length=10)
    to: str | None = Field(None, max_length=10)
    text: str | None = Field(None, max_length=100)  # as typed, for display only


NO_DATE = DateIn.model_validate({"kind": "none"})


class PlaceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    lat: Lat
    lon: Lon
    place_id: str | None = None  # a favourite


class MetaIn(BaseModel):
    """Absent = unchanged; `place: null` clears the place; `date.kind: none` clears the date."""

    model_config = ConfigDict(extra="forbid")
    date: DateIn | None = None
    place: PlaceIn | None = None
    description: str | None = Field(None, max_length=10_000)  # "" clears


class PhotoMetaIn(MetaIn):
    """Photo metadata patch: `*_from_album: true` clears the photo's own value and re-inherits
    that field from its album (used by Undo when the photo had no own value before)."""

    date_from_album: Literal[True] | None = None
    place_from_album: Literal[True] | None = None

    @model_validator(mode="after")
    def _check_inherit(self) -> PhotoMetaIn:
        if self.date_from_album and self.date is not None:
            raise ValueError("date_from_album cannot be combined with a date value")
        if self.place_from_album and self.place is not None:
            raise ValueError("place_from_album cannot be combined with a place value")
        return self


class BatchIn(PhotoMetaIn):
    ids: list[str] = Field(min_length=1, max_length=500)


class MetaOut(BaseModel):
    date: DateIn
    place: PlaceIn | None
    description: str | None
    date_missing: bool  # drives the dismissible "no date" reminder; never blocks export
    album_id: str  # DEFAULT_ALBUM for the built-in Default album
    date_from_album: bool  # the value came from the album's bulk date (or place)
    place_from_album: bool


def date_of(p: Photo | Album) -> DateIn:
    return DateIn.model_validate(
        {"kind": p.date_kind, "from": p.date_from, "to": p.date_to, "text": p.date_text}
    )


def place_of(p: Photo | Album) -> PlaceIn | None:
    if p.place_name is None or p.lat is None or p.lon is None:
        return None
    return PlaceIn(name=p.place_name, lat=p.lat, lon=p.lon, place_id=p.place_id)


def meta_out(p: Photo) -> MetaOut:
    return MetaOut(
        date=date_of(p),
        place=place_of(p),
        description=p.description,
        date_missing=p.date_kind == "none",
        album_id=p.album_id or DEFAULT_ALBUM,
        date_from_album=p.date_from_album,
        place_from_album=p.place_from_album,
    )


def album_ref(db: Db, album_id: str | None) -> str | None:
    """A client's album id as the column value (None: Default); unknown → 422."""
    if album_id in (None, DEFAULT_ALBUM):
        return None
    if db.get(Album, album_id) is None:
        raise HTTPException(422, "album_not_found")
    return album_id


def check(db: Db, body: MetaIn) -> None:
    if (d := body.date) and not dates.validate(d.kind, d.from_, d.to):
        raise HTTPException(422, "invalid_date")
    if (pl := body.place) and pl.place_id and db.get(Place, pl.place_id) is None:
        raise HTTPException(422, "place_not_found")


def set_date(p: Photo | Album, d: DateIn) -> None:
    p.date_kind, p.date_from, p.date_to = d.kind, d.from_, d.to
    p.date_text = None if d.kind == "none" else (d.text or None)


def set_place(p: Photo | Album, pl: PlaceIn | None) -> None:
    p.place_name, p.lat, p.lon, p.place_id = (
        (pl.name, pl.lat, pl.lon, pl.place_id) if pl else (None, None, None, None)
    )


def apply(p: Photo | Album, body: MetaIn) -> None:
    """Write the given fields. On a photo, a written date or place is the photo's own from then
    on: an album never overwrites it (`album_fill`)."""
    given = body.model_fields_set
    if d := body.date:
        set_date(p, d)
        if isinstance(p, Photo):
            p.date_from_album = False
    if "place" in given:
        set_place(p, body.place)
        if isinstance(p, Photo):
            p.place_from_album = False
    if "description" in given and isinstance(p, Photo):
        p.description = body.description or None


def _fill_date(p: Photo, album: Album | None) -> None:
    date = date_of(album) if album else None
    if date and date.kind != "none":
        set_date(p, date)
        p.date_from_album = True
    else:
        set_date(p, NO_DATE)
        p.date_from_album = False


def _fill_place(p: Photo, album: Album | None) -> None:
    place = place_of(album) if album else None
    if place:
        set_place(p, place)
        p.place_from_album = True
    else:
        set_place(p, None)
        p.place_from_album = False


def apply_photo(db: Db, p: Photo, body: PhotoMetaIn) -> None:
    """Apply `body` to `p`, re-inheriting from `p`'s album for any `*_from_album: true` field."""
    apply(p, body)
    if body.date_from_album or body.place_from_album:
        album = db.get(Album, p.album_id) if p.album_id else None
        if body.date_from_album:
            _fill_date(p, album)
        if body.place_from_album:
            _fill_place(p, album)


def album_fill(p: Photo, album: Album | None) -> None:
    """Give the photo `album`'s bulk date and place (None: Default, which has none). Per field:
    a value that came from an album, or an empty field, takes the album's value; a value from
    an album the new one does not replace is cleared; a value entered on the photo stays."""
    if p.date_from_album or p.date_kind in (None, "none"):  # None: a new row, not flushed
        _fill_date(p, album)
    if p.place_from_album or place_of(p) is None:
        _fill_place(p, album)
