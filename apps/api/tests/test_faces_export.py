"""End to end: a scanned page with one portrait -> split -> faces found by the job -> named ->
exported to a folder -> real exiftool reads the names back."""

import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
import synthetic
from fastapi.testclient import TestClient
from immascan_api.models import Export, Photo
from sqlalchemy import select
from sqlalchemy.orm import Session
from synthetic import Print
from test_faces import FIXTURE, engine_of, needs_sface
from test_split import add_scan, run_job, wait_job

pytestmark = [
    needs_sface,
    pytest.mark.skipif(
        shutil.which("exiftool") is None, reason="exiftool missing: dev_exiftool.sh"
    ),
]
NAME = "Ayşe Örnek"  # a made-up name with non-ASCII letters, to prove the round trip


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    r = tmp_path / "export-root"
    r.mkdir()
    monkeypatch.setenv("IMMASCAN_EXPORT_ROOT", str(r))
    return r


def wait_for(check: Any) -> Any:
    for _ in range(300):
        if got := check():
            return got
        time.sleep(0.1)
    raise AssertionError("timed out")


def read_back(path: Path) -> dict[str, Any]:
    out = subprocess.run(
        ["exiftool", "-j", "-n", "-G1", "-struct", "-charset", "exif=utf8", str(path)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )  # fmt: skip
    return dict(json.loads(out.stdout)[0])


def values(v: object) -> list[object]:
    return v if isinstance(v, list) else [v]  # exiftool gives one value as a bare string


def export(client: TestClient, photo_id: str, target: str, **options: object) -> Export:
    res = client.post(
        "/api/exports", json={"photo_ids": [photo_id], "target_id": target, "options": options}
    )
    assert res.status_code == 202, res.text
    assert wait_job(client, res.json()["job_id"])["status"] == "done"
    with Session(engine_of(client)) as s:
        return s.get_one(Export, res.json()["exports"][0]["id"])


def test_import_split_faces_name_export_read_back(
    root: Path, app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `root` first: the job workers copy the environment when the app starts
    portrait = cv2.imread(str(FIXTURE))
    monkeypatch.setattr(  # the print shows the real portrait instead of random shapes
        synthetic, "_content", lambda w, h, seed: np.ascontiguousarray(cv2.resize(portrait, (w, h)))
    )
    scan_id = add_scan(
        app_client, data_dir, [Print(900, 1000, 1020, 1260, 0, seed=1)], size=(1800, 2000)
    )
    assert run_job(app_client, "scan_split", scan_id=scan_id)["status"] == "done"
    with Session(engine_of(app_client)) as s:
        [photo_id] = s.scalars(select(Photo.id).where(Photo.scan_id == scan_id))

    # the job queued by the split finds the face on its own
    faces = wait_for(lambda: app_client.get(f"/api/photos/{photo_id}/faces").json())
    assert len(faces) == 1
    box = faces[0]["box"]
    assert 0.3 < box["x"] < 0.7 and box["w"] < 0.3  # the portrait's face, top right of centre

    # name it; the stage follows from the birth year and the photo's date
    app_client.patch(
        f"/api/photos/{photo_id}",
        json={"date": {"kind": "year", "from": "1975-01-01", "to": "1975-12-31"}},
    )
    person = app_client.post("/api/people", json={"name": NAME, "birth_year": 1970}).json()
    got = app_client.patch(f"/api/faces/{faces[0]['id']}", json={"person_id": person["id"]}).json()
    assert (got["person_id"], got["stage"], got["confirmed"]) == (person["id"], "childhood", True)

    with Session(engine_of(app_client)) as s, s.begin():
        s.get_one(Photo, photo_id).status = "ready"
    target = app_client.post(
        "/api/targets", json={"kind": "folder", "name": "f", "config": {"path": "out"}}
    ).json()["id"]

    done = export(app_client, photo_id, target)
    tags = read_back(root / "out" / (done.remote_ref or "?"))
    [region] = tags["XMP-mwg-rs:RegionInfo"]["RegionList"]
    assert (region["Name"], region["Type"]) == (NAME, "Face")
    area = region["Area"]  # centred, normalised on the exported (oriented) image
    assert area["X"] == pytest.approx(box["x"] + box["w"] / 2, abs=1e-4)
    assert area["Y"] == pytest.approx(box["y"] + box["h"] / 2, abs=1e-4)
    assert (area["W"], area["H"]) == (
        pytest.approx(box["w"], abs=1e-4),
        pytest.approx(box["h"], abs=1e-4),
    )
    assert values(tags["XMP-iptcExt:PersonInImage"]) == [NAME]
    assert f"People|{NAME}" in values(tags["XMP-lr:HierarchicalSubject"])
    assert f"People/{NAME}" in values(tags["XMP-digiKam:TagsList"])
    assert NAME in values(tags["IPTC:Keywords"])
    assert values(tags["XMP-dc:Date"]) == [1975]  # m04's date metadata rides along

    # strip_faces: the same photo again, with no face data at all
    with Session(engine_of(app_client)) as s, s.begin():
        s.get_one(Photo, photo_id).status = "ready"
    stripped = export(app_client, photo_id, target, strip_faces=True)
    bare = read_back(root / "out" / (stripped.remote_ref or "?"))
    assert "ImmaScan" in values(bare["IPTC:Keywords"])
    assert not any(NAME in json.dumps(v, ensure_ascii=False) for v in bare.values())
    assert "XMP-mwg-rs:RegionInfo" not in bare and "XMP-iptcExt:PersonInImage" not in bare


def test_a_photo_without_names_gets_no_regions(
    app_client: TestClient, data_dir: Path, root: Path
) -> None:
    from test_export import add_photo, folder_target, run

    photo_id = add_photo(app_client, data_dir)
    run(app_client, data_dir, [photo_id], folder_target(app_client))
    [exported] = (root / "inbox").glob("*.jpg")
    assert "XMP-mwg-rs:RegionInfo" not in read_back(exported)


def test_strip_faces_is_a_boolean_option(app_client: TestClient, data_dir: Path) -> None:
    from test_export import add_photo, folder_target

    res = app_client.post(
        "/api/exports",
        json={
            "photo_ids": [add_photo(app_client, data_dir)],
            "target_id": folder_target(app_client),
            "options": {"strip_faces": "maybe"},
        },
    )
    assert res.status_code == 422
