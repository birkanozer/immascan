from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from immascan_api import faces, jobs
from immascan_api.models import FaceEmbedding, FaceSample, Job, Person, Photo, PhotoFace
from sqlalchemy.orm import Session
from test_faces import FACE, add_photo, engine_of, needs_sface, rows
from test_photo_meta import add_photos

DAY = {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}


@pytest.fixture(autouse=True)
def hold_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "_claim", lambda *a: None)


def unit(*v: float) -> np.ndarray:  # type: ignore[type-arg]
    a = np.array(v, np.float32)
    return a / np.linalg.norm(a)


def test_rank_takes_each_persons_best_sample_above_the_threshold() -> None:
    samples = [
        ("a", unit(1, 0)),
        ("a", unit(0, 1)),  # an unlike sample of the same person: still a, never an error
        ("b", unit(1, 1)),
        ("c", unit(-1, 0)),
    ]
    got = faces.rank(unit(1, 0.1), samples, 0.5)
    assert [p for p, _ in got] == ["a", "b"]
    assert got[0][1] == pytest.approx(float(unit(1, 0.1) @ unit(1, 0)))
    assert faces.rank(unit(1, 0), [], 0.1) == []


@pytest.mark.parametrize(
    ("birth", "year", "stage"),
    [
        (1970, 1975, "childhood"), (1970, 1982, "childhood"), (1970, 1983, "youth"),
        (1970, 1995, "youth"), (1970, 1996, "adulthood"), (None, 1975, "unknown"),
        (1970, None, "unknown"),
    ],
)  # fmt: skip
def test_stage_from_age(birth: int | None, year: int | None, stage: str) -> None:
    assert faces.stage_for((birth, None, None), (year, None, None)) == stage
    assert faces.stage_for((1970, None, None), (1975, None, None), (3, 30)) == "youth"  # editable


@pytest.mark.parametrize(
    ("birth", "photo", "stage"),
    [
        ((1970, 6, 15), (1983, 5, None), "childhood"),  # birthday not come: still twelve
        ((1970, 6, 15), (1983, 7, None), "youth"),
        ((1970, 6, 15), (1983, 6, None), "youth"),  # same month, a day is missing: by year
        ((1970, 6, 15), (1983, 6, 14), "childhood"),  # same month, both days: not yet
        ((1970, 6, 15), (1983, 6, 15), "youth"),
        ((1970, 6, None), (1983, 5, 31), "childhood"),  # month precision of the birth date
        ((1970, 6, 15), (1983, None, None), "youth"),  # photo has no month: by year
        ((1970, None, None), (1983, 1, 1), "youth"),  # birth has no month: by year
    ],
)
def test_stage_counts_the_birthday_at_month_precision(
    birth: faces.Ymd, photo: faces.Ymd, stage: str
) -> None:
    assert faces.stage_for(birth, photo) == stage


def make_person(client: TestClient, **body: object) -> str:
    res = client.post("/api/people", json={"name": "Someone", **body})
    assert res.status_code == 201
    return str(res.json()["id"])


def test_people_crud_and_validation(app_client: TestClient) -> None:
    pid = make_person(app_client, birth_year=1950, note="n")
    for bad in ({"name": "  "}, {"name": "x", "birth_year": 12}, {"name": "x", "extra": 1}):
        assert app_client.post("/api/people", json=bad).status_code == 422
    got = app_client.get(f"/api/people/{pid}").json()
    assert got["samples"] == {"childhood": 0, "youth": 0, "adulthood": 0, "unknown": 0}
    assert app_client.patch(f"/api/people/{pid}", json={"name": " Ada "}).json()["name"] == "Ada"
    assert (
        app_client.patch(f"/api/people/{pid}", json={"birth_year": None}).json()["birth_year"]
        is None
    )
    assert [p["id"] for p in app_client.get("/api/people").json()] == [pid]
    assert app_client.get("/api/people/nope").json()["detail"] == "person_not_found"


def test_birth_year_change_recomputes_computed_stages_only(app_client: TestClient) -> None:
    [photo_id] = add_photos(app_client)
    with Session(engine_of(app_client)) as s, s.begin():
        s.get_one(Photo, photo_id).date_from = "1990-01"
    pid = make_person(app_client, birth_year=1980)  # ten in 1990: childhood
    with Session(engine_of(app_client)) as s, s.begin():
        s.add_all(
            [
                FaceSample(
                    person_id=pid, crop_path="a", stage="childhood", source_photo_id=photo_id
                ),
                FaceSample(person_id=pid, crop_path="b", stage="youth", source_photo_id=photo_id),
                FaceSample(person_id=pid, crop_path="c", stage="youth"),  # its photo is gone
            ]
        )
    url = f"/api/people/{pid}"
    for body in ({"name": "Renamed"}, {"name": "Renamed", "birth_year": 1980}):
        got = app_client.patch(url, json=body).json()  # the form sends the year on every save
        assert got["samples"] == {"childhood": 1, "youth": 2, "adulthood": 0, "unknown": 0}
    got = app_client.patch(url, json={"birth_year": 1960}).json()  # thirty in 1990
    assert got["samples"] == {"childhood": 0, "youth": 2, "adulthood": 1, "unknown": 0}


@needs_sface
def test_naming_a_face_sets_stage_from_birth_year_and_photo_date(
    app_client: TestClient, data_dir: Path
) -> None:
    photo_id = add_photo(app_client, data_dir)
    with Session(engine_of(app_client)) as s, s.begin():
        s.get_one(Photo, photo_id).date_from = "1975-06"
    pid = make_person(app_client, birth_year=1970)
    face = app_client.post(f"/api/photos/{photo_id}/faces", json={"box": FACE}).json()
    url = f"/api/faces/{face['id']}"
    assert app_client.patch(url, json={"person_id": "nope"}).json()["detail"] == "person_not_found"
    got = app_client.patch(url, json={"person_id": pid}).json()
    assert (got["person_id"], got["stage"], got["confirmed"]) == (pid, "childhood", True)
    assert app_client.patch(url, json={"stage": "adulthood"}).json()["stage"] == "adulthood"
    got = app_client.patch(url, json={"person_id": None}).json()
    assert (got["person_id"], got["confirmed"]) == (None, False)
    assert app_client.get(f"/api/people/{pid}").json()["samples"]["adulthood"] == 0


def add_named(client: TestClient, pid: str, vec: np.ndarray, data: Path) -> str:  # type: ignore[type-arg]
    (data / "faces").mkdir(exist_ok=True)
    with Session(engine_of(client)) as s, s.begin():
        sample = FaceSample(person_id=pid, crop_path="", stage="youth")
        s.add(sample)
        s.flush()
        sample.crop_path = f"faces/{sample.id}.png"
        (data / sample.crop_path).write_bytes(b"png")
        s.add(FaceEmbedding(sample_id=sample.id, model_id=faces.SFACE_ID, vector=vec.tobytes()))
        return sample.id


@needs_sface
def test_suggestions_rank_people_with_bands_and_no_names(
    app_client: TestClient, data_dir: Path
) -> None:
    photo_id = add_photo(app_client, data_dir)
    face = app_client.post(f"/api/photos/{photo_id}/faces", json={"box": FACE}).json()
    with Session(engine_of(app_client)) as s:
        query = np.frombuffer(
            s.get_one(FaceEmbedding, (face["sample_id"], faces.SFACE_ID)).vector, np.float32
        )
    # a person at cosine ~0.9 ("likely"), one at ~0.45 ("maybe"), one far away
    ortho = np.linalg.svd(query[None, :])[2][1]  # a unit vector orthogonal to the query
    near, mid, far = (query * c + ortho * np.sqrt(1 - c * c) for c in (0.9, 0.45, -0.5))
    ids = [make_person(app_client, name=n) for n in ("near", "mid", "far")]
    for pid, vec in zip(ids, (near, mid, far), strict=True):
        add_named(app_client, pid, vec.astype(np.float32), data_dir)
    add_named(app_client, ids[1], (-query).astype(np.float32), data_dir)  # a second, unlike sample
    got = app_client.get(f"/api/faces/{face['id']}/suggestions").json()
    assert [(g["person_id"], g["band"]) for g in got] == [(ids[0], "likely"), (ids[1], "maybe")]
    assert set(got[0]) == {"person_id", "score", "band"}  # ids only, no names
    assert app_client.get("/api/faces/nope/suggestions").status_code == 404


@needs_sface
def test_suggestions_are_empty_without_a_vector(app_client: TestClient, data_dir: Path) -> None:
    photo_id = add_photo(app_client, data_dir)
    face = app_client.post(f"/api/photos/{photo_id}/faces", json={"box": FACE}).json()
    with Session(engine_of(app_client)) as s, s.begin():
        s.query(FaceEmbedding).delete()
    assert app_client.get(f"/api/faces/{face['id']}/suggestions").json() == []


@needs_sface
def test_deleting_a_person_erases_samples_crops_and_embeddings(
    app_client: TestClient, data_dir: Path
) -> None:
    photo_id = add_photo(app_client, data_dir)
    pid, other = make_person(app_client), make_person(app_client, name="Other")
    face = app_client.post(f"/api/photos/{photo_id}/faces", json={"box": FACE}).json()
    app_client.patch(f"/api/faces/{face['id']}", json={"person_id": pid})
    mine = add_named(app_client, pid, unit(1, 0), data_dir)
    theirs = add_named(app_client, other, unit(0, 1), data_dir)
    assert app_client.delete(f"/api/people/{pid}").status_code == 204
    left = {s.id for s in rows(app_client, FaceSample)}
    assert left == {theirs}
    assert not (data_dir / "faces" / f"{mine}.png").exists()
    assert not (data_dir / "faces" / f"{face['sample_id']}.png").exists()
    assert [e.sample_id for e in rows(app_client, FaceEmbedding)] == [theirs]
    assert not rows(app_client, PhotoFace)
    [job] = rows(app_client, Job, Job.kind == "photo_faces")  # the photo gets a fresh look
    assert job.payload == {"photo_id": photo_id}
    assert app_client.delete(f"/api/people/{pid}").status_code == 404


@needs_sface
def test_delete_all_face_data_keeps_people_only(app_client: TestClient, data_dir: Path) -> None:
    photo_id = add_photo(app_client, data_dir)
    pid = make_person(app_client)
    app_client.post(f"/api/photos/{photo_id}/faces", json={"box": FACE})
    add_named(app_client, pid, unit(1, 0), data_dir)
    (data_dir / "faces" / "stray.png").write_bytes(b"x")
    assert app_client.delete("/api/faces-data").status_code == 204
    assert not rows(app_client, FaceSample) and not rows(app_client, FaceEmbedding)
    assert not rows(app_client, PhotoFace)
    assert not (data_dir / "faces").exists()
    assert [p.id for p in rows(app_client, Person)] == [pid]


def test_samples_move_delete_and_serve_their_crop(app_client: TestClient, data_dir: Path) -> None:
    a, b = make_person(app_client), make_person(app_client, name="B")
    sid = add_named(app_client, a, unit(1, 0), data_dir)
    assert app_client.get(f"/api/people/{a}/samples").json() == [
        {"id": sid, "person_id": a, "stage": "youth", "source_photo_id": None}
    ]
    assert app_client.get(f"/api/samples/{sid}/crop").content == b"png"
    got = app_client.patch(
        f"/api/samples/{sid}", json={"person_id": b, "stage": "adulthood"}
    ).json()
    assert (got["person_id"], got["stage"]) == (b, "adulthood")
    assert app_client.patch(f"/api/samples/{sid}", json={"stage": "old"}).status_code == 422
    assert app_client.patch(f"/api/samples/{sid}", json={"person_id": "x"}).status_code == 404
    assert app_client.get(f"/api/people/{b}").json()["samples"]["adulthood"] == 1
    assert app_client.delete(f"/api/samples/{sid}").status_code == 204
    assert not (data_dir / "faces" / f"{sid}.png").exists()
    assert app_client.get(f"/api/samples/{sid}/crop").status_code == 404


@needs_sface
def test_a_new_name_means_a_new_stage(app_client: TestClient, data_dir: Path) -> None:
    photo_id = add_photo(app_client, data_dir)
    with Session(engine_of(app_client)) as s, s.begin():
        s.get_one(Photo, photo_id).date_from = "1980-05"
    young = make_person(app_client, birth_year=1975)
    old = make_person(app_client, name="Old", birth_year=1940)
    face = app_client.post(f"/api/photos/{photo_id}/faces", json={"box": FACE}).json()
    url = f"/api/faces/{face['id']}"
    assert app_client.patch(url, json={"person_id": young}).json()["stage"] == "childhood"
    assert app_client.patch(url, json={"person_id": old}).json()["stage"] == "adulthood"
    # the same person again leaves a stage the user set by hand alone
    app_client.patch(url, json={"stage": "youth"})
    assert app_client.patch(url, json={"person_id": old}).json()["stage"] == "youth"
    assert app_client.patch(url, json={"person_id": None}).json()["stage"] == "unknown"


def test_stage_thresholds_are_editable_and_validated(app_client: TestClient) -> None:
    url = "/api/settings/stage_thresholds"
    assert app_client.get(url).json() == {"youth_from": 13, "adult_from": 26}
    assert app_client.put(url, json={"youth_from": 10, "adult_from": 20}).status_code == 200
    assert app_client.get(url).json() == {"youth_from": 10, "adult_from": 20}
    for bad in (
        {"youth_from": 20, "adult_from": 20}, {"youth_from": 0, "adult_from": 20},
        {"youth_from": 10}, {"youth_from": 10, "adult_from": 20, "x": 1},
    ):  # fmt: skip
        assert app_client.put(url, json=bad).status_code == 422
    assert app_client.get(url).json() == {"youth_from": 10, "adult_from": 20}  # unchanged


@needs_sface
def test_naming_uses_the_edited_thresholds(app_client: TestClient, data_dir: Path) -> None:
    photo_id = add_photo(app_client, data_dir)
    with Session(engine_of(app_client)) as s, s.begin():
        s.get_one(Photo, photo_id).date_from = "1990"
    pid = make_person(app_client, birth_year=1980)  # ten in 1990
    app_client.put("/api/settings/stage_thresholds", json={"youth_from": 8, "adult_from": 30})
    face = app_client.post(f"/api/photos/{photo_id}/faces", json={"box": FACE}).json()
    assert (
        app_client.patch(f"/api/faces/{face['id']}", json={"person_id": pid}).json()["stage"]
        == "youth"
    )


def test_birth_date_validation_and_merge(app_client: TestClient) -> None:
    def post(**body: object) -> int:
        return app_client.post("/api/people", json={"name": "X", **body}).status_code

    assert post(birth_year=1990, birth_month=2, birth_day=28) == 201
    assert post(birth_year=1992, birth_month=2, birth_day=29) == 201  # a leap year
    for bad in (
        {"birth_month": 5},  # month needs year
        {"birth_year": 1990, "birth_day": 5},  # day needs month
        {"birth_year": 1991, "birth_month": 2, "birth_day": 29},  # not a real date
        {"birth_year": 1990, "birth_month": 4, "birth_day": 31},
        {"birth_year": 1990, "birth_month": 13},
        {"birth_year": 1990, "birth_month": 1, "birth_day": 0},
    ):
        assert post(**bad) == 422, bad
    pid = make_person(app_client, birth_year=1992, birth_month=2, birth_day=29)
    url = f"/api/people/{pid}"
    got = app_client.patch(
        url, json={"birth_day": 1}
    ).json()  # merged with the stored month and year
    assert (got["birth_year"], got["birth_month"], got["birth_day"]) == (1992, 2, 1)
    got = app_client.patch(url, json={"birth_day": 29, "birth_year": 1993})
    assert (got.status_code, got.json()["detail"]) == (422, "invalid_birth_date")  # 1993: no 29 Feb
    got = app_client.patch(url, json={"birth_year": None})  # the year cleared under a stored month
    assert (got.status_code, got.json()["detail"]) == (422, "invalid_birth_date")
    got = app_client.patch(url, json={"birth_year": 1992, "birth_month": None, "birth_day": None})
    assert got.json()["birth_month"] is None and got.json()["birth_day"] is None
    got = app_client.get(url).json()
    assert (got["birth_year"], got["birth_month"], got["birth_day"]) == (1992, None, None)


def test_birth_month_change_recomputes_computed_stages_only(app_client: TestClient) -> None:
    [photo_id] = add_photos(app_client)
    with Session(engine_of(app_client)) as s, s.begin():
        p = s.get_one(Photo, photo_id)
        p.date_kind, p.date_from, p.date_to = "month", "1983-06-01", "1983-06-30"
    pid = make_person(app_client, birth_year=1970, birth_month=7)  # twelve in June 1983
    with Session(engine_of(app_client)) as s, s.begin():
        s.add_all(
            [
                FaceSample(
                    person_id=pid, crop_path="a", stage="childhood", source_photo_id=photo_id
                ),
                FaceSample(
                    person_id=pid, crop_path="b", stage="adulthood", source_photo_id=photo_id
                ),
            ]
        )
    url = f"/api/people/{pid}"
    same = {"childhood": 1, "youth": 0, "adulthood": 1, "unknown": 0}
    assert app_client.patch(url, json={"birth_month": 7}).json()["samples"] == same
    got = app_client.patch(url, json={"birth_month": 6}).json()  # month change only: thirteen now
    assert got["samples"] == {"childhood": 0, "youth": 1, "adulthood": 1, "unknown": 0}
    got = app_client.patch(url, json={"birth_month": 7}).json()  # and back; the hand-set one stays
    assert got["samples"] == {"childhood": 1, "youth": 0, "adulthood": 1, "unknown": 0}
