"""Automatic face tags (m14 t05), with synthetic vectors so they run without the SFace weights
(one end-to-end test uses them)."""

from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient
from immascan_api import cleanup, exports, faces, metadata
from immascan_api.models import FaceEmbedding, FaceSample, Job, Person, Photo, PhotoFace, Scan
from sqlalchemy.orm import Session
from test_faces import FACE, add_photo, engine_of, hold_jobs, needs_sface, rows  # noqa: F401

E1, E2 = np.eye(128, dtype=np.float32)[0], np.eye(128, dtype=np.float32)[1]
BAR = faces.SFACE_THRESHOLD + faces.LIKELY_MARGIN  # the default: the "likely" bar


def unit(a: float, b: float) -> np.ndarray:
    v = a * E1 + b * E2
    return (v / np.linalg.norm(v)).astype(np.float32)


def cos(c: float) -> np.ndarray:
    """A vector whose cosine with E1 is `c`."""
    return unit(c, float(np.sqrt(1 - c * c)))


def new_photo(s: Session) -> Photo:
    scan = Scan(source="import", path="scans/a.tif", width=10, height=10)
    s.add(scan)
    s.flush()
    photo = Photo(scan_id=scan.id, index=0, rect={}, master_path="m.tif")
    s.add(photo)
    s.flush()
    return photo


def face(s: Session, photo: Photo, vec: np.ndarray, person: str | None = None) -> PhotoFace:
    sample = FaceSample(crop_path="faces/x.png", source_photo_id=photo.id, person_id=person)
    s.add(sample)
    s.flush()
    s.add(FaceEmbedding(sample_id=sample.id, model_id=faces.SFACE_ID, vector=vec.tobytes()))
    box = PhotoFace(photo_id=photo.id, box=FACE, sample_id=sample.id, confirmed=person is not None)
    s.add(box)
    s.flush()
    return box


def person(s: Session, name: str = "Ali") -> str:
    p = Person(name=name)
    s.add(p)
    s.flush()
    return p.id


def test_only_a_match_at_the_bar_is_tagged_and_it_stays_unconfirmed(
    app_client: TestClient,
) -> None:
    with Session(engine_of(app_client)) as s:
        ali = person(s)
        face(s, new_photo(s), E1, ali)
        photo = new_photo(s)
        close, far = face(s, photo, cos(BAR + 0.05)), face(s, photo, cos(BAR - 0.05))
        faces.auto_tag(s, photo.id, [close, far])
        s.commit()
        assert (close.auto_person_id, far.auto_person_id) == (ali, None)
        sample = s.get_one(FaceSample, close.sample_id)
        assert (sample.person_id, close.confirmed) == (None, False)  # never a sample's name
        got = app_client.get(f"/api/photos/{photo.id}/faces").json()
        assert {f["auto_person_id"] for f in got} == {ali, None}


def test_a_person_gets_one_face_per_photo_best_first(app_client: TestClient) -> None:
    with Session(engine_of(app_client)) as s:
        ali = person(s)
        face(s, new_photo(s), E1, ali)
        photo = new_photo(s)
        good, better = face(s, photo, cos(0.8)), face(s, photo, cos(0.95))
        faces.auto_tag(s, photo.id, [good, better])
        assert (good.auto_person_id, better.auto_person_id) == (None, ali)
        third = face(s, photo, cos(0.99))  # a later face: Ali is already guessed on this photo
        faces.auto_tag(s, photo.id, [third])
        assert third.auto_person_id is None


def test_unconfirmed_auto_tags_are_never_recognition_samples(app_client: TestClient) -> None:
    with Session(engine_of(app_client)) as s:
        ali = person(s)
        face(s, new_photo(s), E1, ali)
        guessed_photo = new_photo(s)
        guessed = face(s, guessed_photo, unit(0.6, 0.8))  # cos 0.6 with Ali: tagged
        faces.auto_tag(s, guessed_photo.id, [guessed])
        assert guessed.auto_person_id == ali
        photo = new_photo(s)
        lookalike = face(s, photo, unit(0.2, 0.98))  # like the guess (0.9), not like Ali (0.2)
        faces.auto_tag(s, photo.id, [lookalike])
        s.commit()
        assert lookalike.auto_person_id is None
        assert app_client.get(f"/api/faces/{lookalike.id}/suggestions").json() == []
        assert app_client.get(f"/api/people/{ali}").json()["samples"]["unknown"] == 1


def test_many_faces_and_people_sharing_one_name_never_error(app_client: TestClient) -> None:
    with Session(engine_of(app_client)) as s:
        ali1, ali2 = person(s), person(s)  # two relatives, one name
        face(s, new_photo(s), E1, ali1)
        face(s, new_photo(s), E2, ali2)
        photo = new_photo(s)
        a, b = face(s, photo, cos(0.95)), face(s, photo, unit(0.05, 1))
        faces.auto_tag(s, photo.id, [a, b])
        s.commit()
        assert (a.auto_person_id, b.auto_person_id) == (ali1, ali2)
        named = exports.named_faces(s, photo.id)
        assert [f.name for f in named] == ["Ali", "Ali"]  # auto tags are written on export
        tags = metadata.build_tags(s.get_one(Photo, photo.id), named, size=(100, 100))
        assert tags["XMP-iptcExt:PersonInImage"] == ["Ali"]
        assert len(tags["XMP-mwg-rs:RegionInfo"]["RegionList"]) == 2
    assert [p["name"] for p in app_client.get("/api/people").json()] == ["Ali", "Ali"]
    assert len(app_client.get(f"/api/photos/{photo.id}/faces").json()) == 2


def test_one_click_confirm_or_change_ends_the_guess(app_client: TestClient) -> None:
    with Session(engine_of(app_client)) as s:
        ali, veli = person(s), person(s, "Veli")
        face(s, new_photo(s), E1, ali)
        photo = new_photo(s)
        first, second = face(s, photo, cos(0.9)), face(s, photo, unit(0.9, 0.1))
        first.auto_person_id = second.auto_person_id = ali
        s.commit()
        first_id, second_id = first.id, second.id
    r = app_client.patch(f"/api/faces/{first_id}", json={"person_id": ali}).json()
    assert (r["person_id"], r["confirmed"], r["auto_person_id"]) == (ali, True, None)
    assert app_client.get(f"/api/people/{ali}").json()["samples"]["unknown"] == 2  # a sample now
    r = app_client.patch(f"/api/faces/{second_id}", json={"person_id": veli}).json()
    assert (r["person_id"], r["auto_person_id"]) == (veli, None)
    with Session(engine_of(app_client)) as s:
        third = face(s, new_photo(s), cos(0.9))
        third.auto_person_id = ali
        s.commit()
        third_id = third.id
    r = app_client.patch(f"/api/faces/{third_id}", json={"person_id": None}).json()  # rejected
    assert (r["person_id"], r["auto_person_id"], r["confirmed"]) == (None, None, False)


def test_cleanup_drops_a_photo_with_only_an_auto_tag_and_its_sample(
    app_client: TestClient, data_dir: Path
) -> None:
    with Session(engine_of(app_client)) as s:
        ali = person(s)
        photo = new_photo(s)
        guessed = face(s, photo, cos(0.9))
        guessed.auto_person_id, photo.status = ali, "exported"
        sample_id = guessed.sample_id
        s.commit()
        assert cleanup.clear_photos(s, data_dir, [photo.id]) == 1
    assert rows(app_client, FaceSample, FaceSample.id == sample_id) == []  # data minimisation


def test_deleting_the_person_clears_the_guess(app_client: TestClient) -> None:
    with Session(engine_of(app_client)) as s:
        ali = person(s)
        guessed = face(s, new_photo(s), cos(0.9))
        guessed.auto_person_id = ali
        s.commit()
        box_id = guessed.id
    assert app_client.delete(f"/api/people/{ali}").status_code == 204
    assert rows(app_client, PhotoFace, PhotoFace.id == box_id)[0].auto_person_id is None


def test_the_bar_setting(app_client: TestClient) -> None:
    got = app_client.get("/api/settings/auto_tag").json()
    assert got == {
        "enabled": True, "bar": round(BAR, 4), "default_bar": round(BAR, 4),
        "min_bar": faces.SFACE_THRESHOLD,
    }  # fmt: skip
    for bad in ({"enabled": True, "bar": 0.2}, {"enabled": True, "bar": 1.5}, {"bar": 0.6}):
        assert app_client.put("/api/settings/auto_tag", json=bad).status_code == 422
    r = app_client.put("/api/settings/auto_tag", json={"enabled": True, "bar": 0.9})
    assert r.json()["bar"] == 0.9
    with Session(engine_of(app_client)) as s:
        ali = person(s)
        face(s, new_photo(s), E1, ali)
        photo = new_photo(s)
        mid = face(s, photo, cos(0.8))  # above the default bar, below the new one
        faces.auto_tag(s, photo.id, [mid])
        assert mid.auto_person_id is None
    app_client.put("/api/settings/auto_tag", json={"enabled": False, "bar": round(BAR, 4)})
    with Session(engine_of(app_client)) as s:
        photo = new_photo(s)
        close = face(s, photo, cos(0.99))
        faces.auto_tag(s, photo.id, [close])
        assert close.auto_person_id is None


@needs_sface
def test_detection_tags_a_known_face(app_client: TestClient, data_dir: Path) -> None:
    named_photo, photo_id = add_photo(app_client, data_dir), add_photo(app_client, data_dir)
    sample = app_client.post(f"/api/photos/{named_photo}/faces", json={"box": FACE}).json()
    with Session(engine_of(app_client)) as s:
        ali = person(s)
        s.commit()
    app_client.patch(f"/api/faces/{sample['id']}", json={"person_id": ali})
    with Session(engine_of(app_client)) as s:
        assert faces.detect_photo(s, data_dir, s.get_one(Photo, photo_id)) == 1
    [got] = app_client.get(f"/api/photos/{photo_id}/faces").json()
    assert (got["auto_person_id"], got["person_id"], got["confirmed"]) == (ali, None, False)


def test_naming_a_person_tags_matching_faces_on_other_unfinished_photos(
    app_client: TestClient,
) -> None:
    with Session(engine_of(app_client)) as s:
        ali, veli = person(s), person(s, "Veli")
        face(s, new_photo(s), E2, veli)
        named_at = face(s, new_photo(s), cos(0.95))  # unnamed until the user names it below
        review, ready, exported = new_photo(s), new_photo(s), new_photo(s)
        ready.status, exported.status = "ready", "exported"
        two = [face(s, review, cos(0.9)), face(s, review, cos(0.8))]  # one face per photo
        on_ready, on_exported = face(s, ready, cos(0.9)), face(s, exported, cos(0.9))
        veli_like = face(s, new_photo(s), unit(0.3, 0.95))  # 0.58 to Ali, 0.95 to Veli
        s.commit()
        ids = [named_at.id, two[0].id, two[1].id, on_ready.id, on_exported.id, veli_like.id]
    r = app_client.patch(f"/api/faces/{ids[0]}", json={"person_id": ali})
    assert r.status_code == 200
    [job] = rows(app_client, Job, Job.kind == "auto_tag_person")
    assert job.payload == {"person_id": ali}  # ids only, never a name
    faces.auto_tag_person(job.payload)
    got = {f.id: f.auto_person_id for f in rows(app_client, PhotoFace)}
    assert [got[i] for i in ids[1:]] == [ali, None, ali, None, None]
    with Session(engine_of(app_client)) as s:
        assert faces.tag_person(s, ali) == 0  # already guessed on those photos: nothing new


def test_a_rejected_person_is_never_guessed_for_that_face_again(app_client: TestClient) -> None:
    with Session(engine_of(app_client)) as s:
        ali = person(s)
        face(s, new_photo(s), E1, ali)
        photo = new_photo(s)
        guessed = face(s, photo, cos(0.9))
        faces.auto_tag(s, photo.id, [guessed])
        s.commit()
        assert guessed.auto_person_id == ali
        box = guessed.id
    r = app_client.patch(f"/api/faces/{box}", json={"person_id": None}).json()  # Not this person
    assert r["auto_person_id"] is None
    with Session(engine_of(app_client)) as s:
        assert faces.tag_person(s, ali) == 0
        again = s.get_one(PhotoFace, box)
        assert again.rejected == [ali] and again.auto_person_id is None
        faces.auto_tag(s, again.photo_id, [again])
        assert again.auto_person_id is None
