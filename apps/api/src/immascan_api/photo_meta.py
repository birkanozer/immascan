"""Metadata fields of a photo (date, place, description): request and response models plus the
check/apply helpers. The routes are in photos.py, whose PATCH models reject every field they do
not know, so a client never believes an ignored change was saved."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.exceptions import HTTPException

from immascan_api import dates, geo
from immascan_api.db import Db
from immascan_api.models import Album, Photo, PhotoOriginal, Place

DEFAULT_ALBUM = "default"  # the API's id for the built-in Default album (album_id IS NULL)

Format = Literal["jpeg", "tiff", "png"]  # of the files that are exported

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
    # the date and place a disc photo's file came with; other photos are left alone
    original: Literal["apply", "dismiss"] | None = None
    # Undo sends back what it got with the date (place) of before: an undone edit is no decision
    date_settled: bool | None = None
    place_settled: bool | None = None
    hint_open: bool | None = None  # with both: the undo of `original`

    @model_validator(mode="after")
    def _check_inherit(self) -> PhotoMetaIn:
        if self.date_from_album and self.date is not None:
            raise ValueError("date_from_album cannot be combined with a date value")
        if self.place_from_album and self.place is not None:
            raise ValueError("place_from_album cannot be combined with a place value")
        own = self.date is not None or "place" in self.model_fields_set
        if self.original and (own or self.date_from_album or self.place_from_album):
            raise ValueError("original cannot be combined with a date or place")
        if self.date_settled is not None and not (self.date or self.date_from_album):
            raise ValueError("date_settled goes with a date")
        if self.place_settled is not None and "place" not in self.model_fields_set:
            raise ValueError("place_settled goes with a place")
        both = (self.date or self.date_from_album) and "place" in self.model_fields_set
        if self.hint_open is not None and not both:
            raise ValueError("hint_open goes with a date and a place")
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
    # disc photos: the user has decided on the date (place) the file came with
    date_settled: bool
    place_settled: bool
    hint_open: bool  # they are offered: not applied or dismissed yet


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
        date_settled=p.original is not None and p.original.date_settled,
        place_settled=p.original is not None and p.original.place_settled,
        hint_open=p.original is not None and p.original.hint_open,
    )


def no_video(p: Photo) -> None:
    """Before a change that only a picture can take."""
    if p.media == "video":
        raise HTTPException(409, "not_for_video")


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


def take_original(db: Db, p: Photo) -> None:
    """Give a disc photo the date and place its file came with, as its own values: the day of the
    camera's date, else the file's date on the disc; the GPS position, named without a network.
    What the file does not say stays as it is, and so does a place the user has decided on
    (`place_settled`: the hint does not offer it). Closes the hint."""
    if (o := p.original) is None:
        return
    if day := (o.taken_at or o.file_date or "")[:10]:
        set_date(p, DateIn.model_validate({"kind": "exact", "from": day, "to": day}))
        p.date_from_album = False
    if o.lat is not None and o.lon is not None and not o.place_settled:
        with db.no_autoflush:  # the lookup must not hold the write lock
            near = geo.nearest_local(db, o.lat, o.lon)
        name = near.name[:200] if near else f"{o.lat:.5f}, {o.lon:.5f}"
        set_place(p, PlaceIn(name=name, lat=o.lat, lon=o.lon))
        p.place_from_album = False
    settle(o, date=True, place=True)
    o.hint_open = False


def settle(o: PhotoOriginal, *, date: bool, place: bool) -> None:
    """The user has decided on what the file says about these. From then on a photo without a date
    (place) is one that shall have none, also while the hint is open for the other. What the file
    does not say (yet: a better copy may) is not decided."""
    o.date_settled = o.date_settled or (date and o.taken_at is not None)
    o.place_settled = o.place_settled or (place and o.lat is not None)


def apply_photo(db: Db, p: Photo, body: PhotoMetaIn) -> None:
    """Apply `body` to `p`, re-inheriting from `p`'s album for any `*_from_album: true` field."""
    apply(p, body)
    if body.original == "apply":
        take_original(db, p)
    elif o := p.original:
        dismiss, given = body.original is not None, body.model_fields_set
        settle(
            o,
            date=dismiss or bool(body.date or body.date_from_album),
            place=dismiss or "place" in given or bool(body.place_from_album),
        )
        if body.date_settled is not None:
            o.date_settled = body.date_settled
        if body.place_settled is not None:
            o.place_settled = body.place_settled
        if body.hint_open is not None:
            o.hint_open = body.hint_open
        o.hint_open = o.hint_open and not dismiss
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
