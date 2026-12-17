from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import write_jpeg
from fastapi.testclient import TestClient
from immascan_api import jobs
from immascan_api.cleanup import clear_photos, run_cleanup
from immascan_api.exports import run_export
from immascan_api.models import (
    Export,
    ExportHash,
    ExportTarget,
    FaceEmbedding,
    FaceSample,
    Job,
    Person,
    Photo,
    PhotoFace,
    Place,
    Scan,
    Setting,
)
from sqlalchemy.orm import Session
from test_export import folder_target


@pytest.fixture(autouse=True)
def hold_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "_claim", lambda *a: None)  # tests run handlers themselves


BOX = {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}  # the person's face is named, so exports write it


def seed(
    client: TestClient, data: Path, status: str = "exported", days_ago: int = 0
) -> dict[str, str]:
    """One scan with one photo, a place, a person with a face sample, an export hash."""
    (data / "m").mkdir(exist_ok=True, parents=True)
    for f in ("scan.tif", "master.tif", "face.jpg"):
        (data / "m" / f).write_bytes(b"x")
    write_jpeg(data / "m" / "render.jpg")
    with Session(client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        place = Place(name="p", lat=1, lon=2, source="map")
        person = Person(name="Someone")
        scan = Scan(source="import", path="m/scan.tif", width=1, height=1)
        s.add_all([place, person, scan])
        s.flush()
        photo = Photo(
            scan_id=scan.id,
            index=0,
            rect={},
            master_path="m/master.tif",
            render_path="m/render.jpg",
            status=status,
            place_id=place.id,
            exported_at=(datetime.now(UTC) - timedelta(days=days_ago)).isoformat(),
            phash="a",
            dhash="b",
        )
        s.add(photo)
        s.flush()
        sample = FaceSample(person_id=person.id, crop_path="m/face.jpg", source_photo_id=photo.id)
        s.add(sample)
        s.flush()
        s.add_all(
            [
                FaceEmbedding(sample_id=sample.id, model_id="m1", vector=b"v"),
                PhotoFace(photo_id=photo.id, box=BOX, sample_id=sample.id),
                ExportHash(phash="a", dhash="b"),
            ]
        )
        d = data / "photos" / photo.id
        d.mkdir(parents=True)
        for f in ("preview.jpg", "dustmask.png"):
            (d / f).write_bytes(b"x")
        (data / "m" / f"{scan.id}.preview.jpg").write_bytes(b"x")  # the scan's own preview
        return {"photo": photo.id, "scan": scan.id, "sample": sample.id}


def counts(client: TestClient) -> dict[str, int]:
    with Session(client.app.state.engine) as s:  # type: ignore[attr-defined]
        return {
            t.__tablename__: s.query(t).count()
            for t in (Photo, Scan, PhotoFace, FaceSample, FaceEmbedding, ExportHash, Person, Place)
        }


def assert_cleared(client: TestClient, data: Path, ids: dict[str, str]) -> None:
    assert counts(client) == {
        "photos": 0, "scans": 0, "photo_faces": 0,  # gone
        "face_samples": 1, "face_embeddings": 1, "export_hashes": 1,  # kept
        "people": 1, "places": 1,
    }  # fmt: skip
    for gone in ("scan.tif", "master.tif", "render.jpg"):
        assert not (data / "m" / gone).exists()
    assert not list((data / "m").glob("*.preview.jpg"))  # the scan's preview went with it
    assert (data / "m" / "face.jpg").exists()  # the sample's crop survives
    assert not (data / "photos" / ids["photo"]).exists()  # preview, dust mask and the folder
    with Session(client.app.state.engine) as s:  # type: ignore[attr-defined]
        sample = s.get(FaceSample, ids["sample"])
        assert sample is not None and sample.source_photo_id is None


def test_clear_exported_keeps_people_samples_hashes(app_client: TestClient, data_dir: Path) -> None:
    ids = seed(app_client, data_dir)
    r = app_client.post("/api/cleanup")
    assert r.status_code == 202
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        job = s.get(Job, r.json()["job_id"])
        assert job is not None
        run_cleanup(job.payload)
    assert_cleared(app_client, data_dir, ids)


def test_only_exported_photos_are_cleared(app_client: TestClient, data_dir: Path) -> None:
    ids = seed(app_client, data_dir, status="ready")
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert clear_photos(s, data_dir, [ids["photo"]]) == 0
    assert counts(app_client)["photos"] == 1 and (data_dir / "m" / "master.tif").exists()


def test_cleanup_reports_progress(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(app_client, data_dir)
    seen: list[float] = []
    monkeypatch.setattr(jobs, "report", lambda _p, f: seen.append(f) or True)
    run_cleanup({"mode": "exported"})
    assert seen == [1.0] and counts(app_client)["photos"] == 0


def test_scan_stays_while_it_has_other_photos(app_client: TestClient, data_dir: Path) -> None:
    ids = seed(app_client, data_dir)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.add(
            Photo(scan_id=ids["scan"], index=1, rect={}, master_path="m/other.tif", status="ready")
        )
    run_cleanup({"mode": "exported"})
    assert counts(app_client)["scans"] == 1 and (data_dir / "m" / "scan.tif").exists()
    assert counts(app_client)["photos"] == 1


def test_files_outside_the_data_dir_are_never_deleted(
    app_client: TestClient, data_dir: Path
) -> None:
    ids = seed(app_client, data_dir)
    outside = data_dir.parent / "outside.txt"
    outside.write_text("keep")
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        photo = s.get(Photo, ids["photo"])
        assert photo is not None
        photo.master_path = "../outside.txt"
    run_cleanup({"mode": "exported"})
    assert outside.read_text() == "keep"


def test_after_days_policy(app_client: TestClient, data_dir: Path) -> None:
    ids = seed(app_client, data_dir, days_ago=40)
    run_cleanup({"mode": "policy"})  # default policy is manual: nothing happens
    assert counts(app_client)["photos"] == 1
    r = app_client.patch("/api/cleanup", json={"policy": "after_days", "days": 60})
    assert r.json() == {"policy": "after_days", "days": 60, "exported": 1, "scans": 1}
    run_cleanup({"mode": "policy"})  # 40 days old, limit 60
    assert counts(app_client)["photos"] == 1
    app_client.patch("/api/cleanup", json={"days": 30})
    run_cleanup({"mode": "policy"})
    assert_cleared(app_client, data_dir, ids)


def test_settings_validation(app_client: TestClient) -> None:
    assert app_client.get("/api/cleanup").json() == {
        "policy": "manual",
        "days": 30,
        "exported": 0,
        "scans": 0,
    }
    assert app_client.patch("/api/cleanup", json={"policy": "sometimes"}).status_code == 422
    assert app_client.patch("/api/cleanup", json={"days": 0}).status_code == 422


def make_export(client: TestClient, data: Path, tid: str, ids: dict[str, str]) -> dict[str, object]:
    write_jpeg(data / "m" / "render.jpg")
    with Session(client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        photo = s.get(Photo, ids["photo"])
        assert photo is not None
        photo.status = "ready"
    r = client.post("/api/exports", json={"photo_ids": [ids["photo"]], "target_id": tid})
    with Session(client.app.state.engine) as s:  # type: ignore[attr-defined]
        job = s.get(Job, r.json()["job_id"])
        assert job is not None
        return job.payload


def test_auto_policy_cleans_after_the_target_confirmed(
    app_client: TestClient, data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMMASCAN_EXPORT_ROOT", str(tmp_path / "root"))
    (tmp_path / "root").mkdir()
    ids = seed(app_client, data_dir)
    app_client.patch("/api/cleanup", json={"policy": "auto"})
    payload = make_export(app_client, data_dir, folder_target(app_client), ids)
    run_export(payload)
    assert len(list((tmp_path / "root" / "inbox").iterdir())) == 1  # delivered first
    assert counts(app_client)["photos"] == 0


def test_auto_policy_keeps_a_photo_whose_export_failed(
    app_client: TestClient, data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMMASCAN_EXPORT_ROOT", str(tmp_path / "root"))
    (tmp_path / "root").mkdir()
    ids = seed(app_client, data_dir)
    app_client.patch("/api/cleanup", json={"policy": "auto"})
    payload = make_export(app_client, data_dir, folder_target(app_client), ids)
    (data_dir / "m" / "render.jpg").unlink()
    with pytest.raises(jobs.JobError, match="export_failed"):
        run_export(payload)
    assert counts(app_client)["photos"] == 1
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert s.query(Export).one().status == "failed"
        assert s.get(Setting, "cleanup_policy") is not None


def test_state_counts_what_clear_would_remove(app_client: TestClient, data_dir: Path) -> None:
    ids = seed(app_client, data_dir)
    assert app_client.get("/api/cleanup").json()["scans"] == 1
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.add(Photo(scan_id=ids["scan"], index=1, rect={}, master_path="m/o.tif", status="ready"))
    got = app_client.get("/api/cleanup").json()
    assert (got["exported"], got["scans"]) == (1, 0)  # the scan still has a photo left
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        target = ExportTarget(kind="folder", name="x", config={"path": ""})
        s.add(target)
        s.flush()
        s.add(Export(photo_id=ids["photo"], target_id=target.id, status="failed"))
    assert app_client.get("/api/cleanup").json()["exported"] == 0  # a failed send keeps it


def test_exported_photo_with_missing_master_still_cleans_its_scan(
    app_client: TestClient, data_dir: Path
) -> None:
    """A missing master on an exported photo is not an uncut photo: once every photo of the
    scan is exported (or deleted), cleanup removes the scan and its raw file too."""
    ids = seed(app_client, data_dir)
    (data_dir / "m" / "master.tif").unlink()
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        other = Photo(scan_id=ids["scan"], index=1, rect={}, master_path="m/o.tif", status="ready")
        s.add(other)
        s.flush()
        other_id = other.id
    run_cleanup({"mode": "exported"})
    # the exported photo went, but the scan stays while the ready photo is still on it
    assert counts(app_client)["photos"] == 1 and counts(app_client)["scans"] == 1
    assert (data_dir / "m" / "scan.tif").exists()
    # once that second photo is exported too (even without its master), the scan goes
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.get_one(Photo, other_id).status = "exported"
    run_cleanup({"mode": "exported"})
    assert_cleared(app_client, data_dir, ids)
