"""People, their face samples and suggestions (FR-31..33, FR-35). Erasure follows
05-compliance: deleting a person or a sample removes crops and embeddings with it. Suggestions
return person ids, never names, and nothing here logs names or vectors."""

import calendar
import shutil
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import faces, video_scan
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db
from immascan_api.faces import Stage
from immascan_api.models import FaceSample, Person, Photo, PhotoFace, Setting

router = APIRouter(prefix="/api", tags=["people"], dependencies=[Depends(require_session)])

TOP = 5

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Year = Annotated[int, Field(ge=1800, le=2200)]
Month = Annotated[int, Field(ge=1, le=12)]
Day = Annotated[int, Field(ge=1, le=31)]


class SuggestionOut(BaseModel):
    person_id: str
    score: float
    band: str  # likely | maybe


@router.get("/faces/{face_id}/suggestions")
def suggestions(face_id: str, db: Db) -> list[SuggestionOut]:
    _, sample = faces.get_face(db, face_id)
    model_id = faces.active_model(db)
    likely = faces.threshold(db, model_id) + faces.LIKELY_MARGIN
    return [
        SuggestionOut(person_id=p, score=round(s, 4), band="likely" if s >= likely else "maybe")
        for p, s in faces.matches(db, sample.id, model_id)[:TOP]
    ]


class AutoTagIn(BaseModel):
    """Tag faces automatically when the best match reaches `bar` (cosine, Settings > General)."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool
    bar: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class AutoTagOut(AutoTagIn):
    default_bar: float  # the "likely" bar of the active embedder
    min_bar: float  # its threshold: no match below it is ever made


def _auto_tag(db: Session) -> AutoTagOut:
    enabled, margin = faces.auto_tag_setting(db)
    base = faces.threshold(db, faces.active_model(db))
    return AutoTagOut(
        enabled=enabled,
        bar=round(base + margin, 4),
        default_bar=round(base + faces.LIKELY_MARGIN, 4),
        min_bar=round(base, 4),
    )


@router.get("/settings/auto_tag")
def get_auto_tag(db: Db) -> AutoTagOut:
    return _auto_tag(db)


@router.put("/settings/auto_tag")
def put_auto_tag(body: AutoTagIn, db: Db) -> AutoTagOut:
    base = faces.threshold(db, faces.active_model(db))
    if body.bar < round(base, 4):
        raise HTTPException(422, "invalid_auto_tag_bar")
    db.merge(Setting(key="auto_tag", value={"enabled": body.enabled, "margin": body.bar - base}))
    db.commit()
    return _auto_tag(db)


class StageThresholds(BaseModel):
    """The ages where youth and adulthood start (FR-32; Settings > General)."""

    model_config = ConfigDict(extra="forbid")
    youth_from: Annotated[int, Field(ge=1, le=100)]
    adult_from: Annotated[int, Field(ge=2, le=120)]

    @model_validator(mode="after")
    def ordered(self) -> StageThresholds:
        if self.youth_from >= self.adult_from:
            raise ValueError("thresholds_not_ordered")
        return self


@router.get("/settings/stage_thresholds")
def get_stage_thresholds(db: Db) -> StageThresholds:
    youth, adult = faces.stage_thresholds(db)
    return StageThresholds(youth_from=youth, adult_from=adult)


@router.put("/settings/stage_thresholds")
def put_stage_thresholds(body: StageThresholds, db: Db) -> StageThresholds:
    db.merge(Setting(key="stage_thresholds", value=[body.youth_from, body.adult_from]))
    db.commit()
    return body


class PersonIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name
    note: Annotated[str, Field(max_length=1000)] | None = None
    birth_year: Year | None = None
    birth_month: Month | None = None
    birth_day: Day | None = None


class PersonPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name | None = None
    note: Annotated[str, Field(max_length=1000)] | None = None
    birth_year: Year | None = None
    birth_month: Month | None = None
    birth_day: Day | None = None


class PersonOut(BaseModel):
    id: str
    name: str
    note: str | None
    birth_year: int | None
    birth_month: int | None
    birth_day: int | None
    samples: dict[str, int]  # per stage


def _check_birth(year: int | None, month: int | None, day: int | None) -> None:
    """A month needs the year, a day the month, and the date must exist (29 Feb: leap years)."""
    if (month and not year) or (day and not month):
        raise HTTPException(422, "invalid_birth_date")
    if day and year and month and day > calendar.monthrange(year, month)[1]:
        raise HTTPException(422, "invalid_birth_date")


def _person(db: Session, person_id: str) -> Person:
    if (person := db.get(Person, person_id)) is None:
        raise HTTPException(404, "person_not_found")
    return person


def _counts(db: Session, person_id: str | None = None) -> dict[str, dict[str, int]]:
    stmt = select(FaceSample.person_id, FaceSample.stage, func.count()).group_by(
        FaceSample.person_id, FaceSample.stage
    )
    if person_id:
        stmt = stmt.where(FaceSample.person_id == person_id)
    out: dict[str, dict[str, int]] = {}
    for pid, stage, n in db.execute(stmt):
        if pid:
            out.setdefault(pid, {})[stage] = n
    return out


def _out(person: Person, counts: dict[str, dict[str, int]]) -> PersonOut:
    have = counts.get(person.id, {})
    return PersonOut(
        id=person.id, name=person.name, note=person.note,
        birth_year=person.birth_year, birth_month=person.birth_month, birth_day=person.birth_day,
        samples={s: have.get(s, 0) for s in ("childhood", "youth", "adulthood", "unknown")},
    )  # fmt: skip


@router.get("/people")
def list_people(db: Db) -> list[PersonOut]:
    # shortcut: no paging, a family archive has tens of people, upgrade past a few thousand
    counts = _counts(db)
    return [_out(p, counts) for p in db.scalars(select(Person).order_by(Person.name, Person.id))]


@router.post("/people", status_code=201)
def create_person(body: PersonIn, db: Db) -> PersonOut:
    _check_birth(body.birth_year, body.birth_month, body.birth_day)
    person = Person(**body.model_dump())
    db.add(person)
    db.commit()
    return _out(person, {})


@router.get("/people/{person_id}")
def get_person(person_id: str, db: Db) -> PersonOut:
    return _out(_person(db, person_id), _counts(db, person_id))


@router.patch("/people/{person_id}")
def patch_person(person_id: str, body: PersonPatch, db: Db) -> PersonOut:
    person = _person(db, person_id)
    old_birth = faces.birth_of(person)
    for key in body.model_fields_set:
        value = getattr(body, key)
        if key == "name" and value is None:
            continue  # a name is required
        setattr(person, key, value)
    _check_birth(*faces.birth_of(person))  # the merged date; shortcut: refused, never auto-cleared
    if faces.birth_of(person) != old_birth:
        # a hand-set stage (not what the old date gives) stays; shortcut: a sample whose photo
        # was deleted keeps its stage (no year is stored on it), and one whose photo date changed
        # after naming counts as hand-set; upgrade by storing the year the stage was computed from
        thresholds = faces.stage_thresholds(db)
        stmt = (
            select(FaceSample, Photo)
            .join(Photo, Photo.id == FaceSample.source_photo_id)
            .where(FaceSample.person_id == person.id)
        )
        for sample, photo in db.execute(stmt):
            taken = faces.photo_date(photo)
            if sample.stage == faces.stage_for(old_birth, taken, thresholds):
                sample.stage = faces.stage_for(faces.birth_of(person), taken, thresholds)
    db.commit()
    return _out(person, _counts(db, person_id))


def _erase(db: Session, where: Any) -> list[str]:
    """Delete the samples matching `where` (embeddings and boxes cascade) and return their crop
    paths for the caller to unlink after its commit. Also queues a fresh look at the photos
    that lost a box, so their faces come back unnamed."""
    ids = list(db.scalars(select(FaceSample.id).where(where)))
    crops = list(db.scalars(select(FaceSample.crop_path).where(FaceSample.id.in_(ids))))
    photos = set(db.scalars(select(PhotoFace.photo_id).where(PhotoFace.sample_id.in_(ids))))
    db.execute(delete(FaceSample).where(FaceSample.id.in_(ids)))
    for photo_id in photos:
        faces.enqueue_detect(db, photo_id)
    return crops


@router.delete("/people/{person_id}", status_code=204)
def delete_person(person_id: str, db: Db) -> None:
    """Erases the person with every sample, crop and embedding (05-compliance)."""
    person = _person(db, person_id)
    crops = _erase(db, FaceSample.person_id == person.id)
    db.delete(person)
    db.commit()
    faces.unlink_crops(Settings.from_env().data, crops)


@router.delete("/faces-data", status_code=204)
def delete_all_face_data(db: Db) -> None:
    """ "Delete all face data": every sample, embedding and crop. People (names, birth dates)
    stay; their face samples are gone."""
    db.execute(delete(FaceSample))  # embeddings and boxes cascade
    video_scan.forget_faces(db)
    db.commit()
    data = Settings.from_env().data
    shutil.rmtree(data / "faces", ignore_errors=True)
    video_scan.drop_state(data)


class SampleOut(BaseModel):
    id: str
    person_id: str | None
    stage: str
    source_photo_id: str | None


@router.get("/people/{person_id}/samples")
def list_samples(person_id: str, db: Db) -> list[SampleOut]:
    # shortcut: all samples of one person in one response, upgrade if one person has thousands
    _person(db, person_id)
    rows = db.scalars(
        select(FaceSample).where(FaceSample.person_id == person_id).order_by(FaceSample.id)
    )
    return [SampleOut.model_validate(s, from_attributes=True) for s in rows]


class SamplePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    person_id: str | None = None
    stage: Stage | None = None


def _sample(db: Session, sample_id: str) -> FaceSample:
    if (sample := db.get(FaceSample, sample_id)) is None:
        raise HTTPException(404, "sample_not_found")
    return sample


@router.patch("/samples/{sample_id}")
def patch_sample(sample_id: str, body: SamplePatch, db: Db) -> SampleOut:
    """Move a sample to another stage or person."""
    sample = _sample(db, sample_id)
    if body.person_id is not None:
        sample.person_id = _person(db, body.person_id).id
        faces.enqueue_tag_person(db, sample.person_id)
    if body.stage is not None:
        sample.stage = body.stage
    db.commit()
    return SampleOut.model_validate(sample, from_attributes=True)


@router.delete("/samples/{sample_id}", status_code=204)
def delete_sample(sample_id: str, db: Db) -> None:
    sample = _sample(db, sample_id)
    crops = _erase(db, FaceSample.id == sample.id)
    db.commit()
    faces.unlink_crops(Settings.from_env().data, crops)


@router.get("/samples/{sample_id}/crop")
def sample_crop(sample_id: str, db: Db) -> FileResponse:
    sample = _sample(db, sample_id)
    path = Settings.from_env().data / sample.crop_path
    if not path.is_file():
        raise HTTPException(404, "sample_not_found")
    return FileResponse(
        path, media_type="image/png", headers={"Cache-Control": "private, no-store"}
    )
