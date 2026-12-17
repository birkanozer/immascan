"""End to end: split a synthetic page, edit a photo's metadata, export to a folder, read the
file back with exiftool."""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import restore
from immascan_api.models import Photo
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_export import folder_target, run
from test_split import THREE, add_scan, photos, run_job


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    r = tmp_path / "export-root"
    r.mkdir()
    monkeypatch.setenv("IMMASCAN_EXPORT_ROOT", str(r))
    return r


@pytest.mark.skipif(shutil.which("exiftool") is None, reason="exiftool not installed here")
def test_split_edit_export_writes_the_tags_into_an_upright_file(
    app_client: TestClient, data_dir: Path, root: Path
) -> None:
    scan_id = add_scan(app_client, data_dir, THREE)
    assert run_job(app_client, "scan_split", scan_id=scan_id)["status"] == "done"
    rows = photos(app_client, scan_id)
    pid, rect = rows[0].id, rows[0].rect

    r = app_client.patch(
        f"/api/photos/{pid}",
        json={
            "rotation": 90,
            "date": {"kind": "exact", "from": "1975-06-12", "to": "1975-06-12"},
            "place": {"name": "Bursa, Bursa, Türkiye", "lat": 40.18, "lon": 29.06},
            "description": "Piknik\nçay",
        },
    )
    assert r.status_code == 200, r.text
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.get_one(Photo, pid).status = "ready"

    run(app_client, data_dir, [pid], folder_target(app_client))
    [out] = (root / "inbox").glob("*.jpg")
    tags = json.loads(
        subprocess.run(
            ["exiftool", "-j", "-n", "-G1", "-charset", "exif=utf8", str(out)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout
    )[0]
    assert tags["ExifIFD:DateTimeOriginal"] == "1975:06:12 12:00:00"
    assert (tags["GPS:GPSLatitudeRef"], tags["GPS:GPSLongitudeRef"]) == ("N", "E")
    assert tags["GPS:GPSLatitude"] == pytest.approx(40.18)
    assert tags["XMP-dc:Description"] == "Piknik\nçay"
    assert tags["XMP-photoshop:City"] == "Bursa" and tags["XMP-photoshop:Country"] == "Türkiye"
    assert tags["XMP-xmp:CreatorTool"].startswith("ImmaScan v")
    assert tags["IPTC:Keywords"] == "ImmaScan"
    assert tags.get("IFD0:Orientation", 1) == 1  # the rotation is baked into the pixels
    img = pyvips.Image.new_from_file(str(out))
    assert (img.width, img.height) == (round(rect["h"]), round(rect["w"]))  # turned upright


@pytest.mark.skipif(shutil.which("exiftool") is None, reason="exiftool not installed here")
def test_lossless_export_and_a_tagged_master(
    app_client: TestClient, data_dir: Path, root: Path
) -> None:
    scan_id = add_scan(app_client, data_dir, THREE)
    assert run_job(app_client, "scan_split", scan_id=scan_id)["status"] == "done"
    pid = photos(app_client, scan_id)[0].id
    date = {"kind": "exact", "from": "1975-06-12", "to": "1975-06-12"}
    assert app_client.patch(f"/api/photos/{pid}", json={"rotation": 90, "date": date}).is_success
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        photo = s.get_one(Photo, pid)
        photo.status = "ready"
        master = data_dir / photo.master_path
    before = hashlib.sha256(master.read_bytes()).hexdigest()

    run(app_client, data_dir, [pid], folder_target(app_client), format="tiff", include_master=True)
    [out] = (root / "inbox").glob("*_001.tif")
    [copy] = (root / "inbox").glob("*-master.tif")
    with Session(engine) as s:
        photo = s.get_one(Photo, pid)
        assert photo.status == "exported"
        want = restore.process(data_dir, photo).numpy()  # from the master, not the JPEG render
    assert (pyvips.Image.new_from_file(str(out)).numpy() == want).all()
    assert tags(out)["ExifIFD:DateTimeOriginal"] == "1975:06:12 12:00:00"
    got = tags(copy)
    assert got["ExifIFD:DateTimeOriginal"] == "1975:06:12 12:00:00"
    assert got["IFD0:Orientation"] == 6  # the master is not turned: viewers turn it
    assert hashlib.sha256(master.read_bytes()).hexdigest() == before  # the stored one untouched


def tags(path: Path) -> dict[str, object]:
    out = subprocess.run(
        ["exiftool", "-j", "-n", "-G1", str(path)], capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout)[0]  # type: ignore[no-any-return]
