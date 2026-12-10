"""Metadata fields of a photo (date, place, description): request and response models plus the
check/apply helpers. The routes are in photos.py, whose PATCH models reject every field they do
not know, so a client never believes an ignored change was saved."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from immascan_api import dates
from immascan_api.db import Db
from immascan_api.models import Photo, Place

Lat = Annotated[float, Field(ge=-90, le=90)]
Lon = Annotated[float, Field(ge=-180, le=180)]


class DateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["exact", "month", "year", "season", "decade", "range", "none"]
    from_: str | None = Field(None, alias="from", max_length=10)
    to: str | None = Field(None, max_length=10)
    text: str | None = Field(None, max_length=100)  # as typed, for display only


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


class BatchIn(MetaIn):
    ids: list[str] = Field(min_length=1, max_length=500)


class MetaOut(BaseModel):
    date: DateIn
    place: PlaceIn | None
    description: str | None
    date_missing: bool  # drives the dismissible "no date" reminder; never blocks export


def meta_out(p: Photo) -> MetaOut:
    has_place = p.place_name is not None and p.lat is not None and p.lon is not None
    place = (
        PlaceIn(name=p.place_name or "", lat=p.lat or 0, lon=p.lon or 0, place_id=p.place_id)
        if has_place
        else None
    )
    date = DateIn.model_validate(
        {"kind": p.date_kind, "from": p.date_from, "to": p.date_to, "text": p.date_text}
    )
    return MetaOut(
        date=date, place=place, description=p.description, date_missing=p.date_kind == "none"
    )


def check(db: Db, body: MetaIn) -> None:
    if (d := body.date) and not dates.validate(d.kind, d.from_, d.to):
        raise HTTPException(422, "invalid_date")
    if (pl := body.place) and pl.place_id and db.get(Place, pl.place_id) is None:
        raise HTTPException(422, "place_not_found")


def apply(p: Photo, body: MetaIn) -> None:
    given = body.model_fields_set
    if d := body.date:
        p.date_kind, p.date_from, p.date_to = d.kind, d.from_, d.to
        p.date_text = None if d.kind == "none" else (d.text or None)
    if "place" in given:
        pl = body.place
        p.place_name, p.lat, p.lon, p.place_id = (
            (pl.name, pl.lat, pl.lon, pl.place_id) if pl else (None, None, None, None)
        )
    if "description" in given:
        p.description = body.description or None
