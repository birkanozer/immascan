"""Favourite places (name + coordinates). Photos keep their own copy of name and coordinates,
so deleting a favourite only clears the link (`photos.place_id` is SET NULL)."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from starlette.exceptions import HTTPException

from immascan_api.auth import require_session
from immascan_api.db import Db
from immascan_api.models import Place
from immascan_api.photo_meta import Lat, Lon

router = APIRouter(prefix="/api/places", tags=["places"], dependencies=[Depends(require_session)])

Name = Annotated[str, Field(min_length=1, max_length=200)]


class PlaceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    lat: Lat
    lon: Lon
    source: Literal["geonames", "nominatim", "map"] = "map"
    source_ref: str | None = Field(None, max_length=100)


class PlacePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name | None = None
    lat: Lat | None = None
    lon: Lon | None = None


class PlaceOut(PlaceIn):
    model_config = ConfigDict(from_attributes=True)
    id: str


class PlacePage(BaseModel):
    items: list[PlaceOut]
    next_cursor: str | None


def _get(db: Db, place_id: str) -> Place:
    if (p := db.get(Place, place_id)) is None:
        raise HTTPException(404, "place_not_found")
    return p


@router.get("")
def list_places(
    db: Db, limit: Annotated[int, Query(ge=1, le=200)] = 100, cursor: str | None = None
) -> PlacePage:
    """Oldest first (UUIDv7 ids); `cursor` is the last id seen."""
    stmt = select(Place).order_by(Place.id).limit(limit + 1)
    if cursor:
        stmt = stmt.where(Place.id > cursor)
    rows = list(db.scalars(stmt))
    page = rows[:limit]
    return PlacePage(
        items=[PlaceOut.model_validate(p) for p in page],
        next_cursor=page[-1].id if len(rows) > limit else None,
    )


@router.post("", status_code=201)
def create_place(body: PlaceIn, db: Db) -> PlaceOut:
    p = Place(**body.model_dump())
    db.add(p)
    db.commit()
    return PlaceOut.model_validate(p)


@router.patch("/{place_id}")
def patch_place(place_id: str, body: PlacePatch, db: Db) -> PlaceOut:
    p = _get(db, place_id)
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(p, k, v)
    db.commit()
    return PlaceOut.model_validate(p)


@router.delete("/{place_id}", status_code=204)
def delete_place(place_id: str, db: Db) -> None:
    db.delete(_get(db, place_id))
    db.commit()
