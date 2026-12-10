import hashlib
from pathlib import Path

import numpy as np
import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import exports, imaging
from immascan_api.models import Photo
from numpy.typing import NDArray
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from test_split import THREE, add_scan, photos, run_job, wait_job


def upright_face(bgr: NDArray[np.uint8]) -> list[float]:
    """Stand-in detector: 'sees a face' when the red marker sits top-left (upright photo)."""
    h, w = bgr.shape[:2]
    return [0.9, 0.85] if bgr[: h // 4, : w // 4, 2].mean() > 200 else []


def marked(k: int) -> NDArray[np.uint8]:
    img = np.zeros((300, 400, 3), np.uint8)
    img[:110, :110] = (0, 0, 255)  # BGR red, top-left when upright
    return np.ascontiguousarray(np.rot90(img, -k))  # scanned turned k * 90° clockwise


@pytest.mark.parametrize(("k", "rotation"), [(0, 0), (1, 270), (2, 180), (3, 90)])
def test_orient_votes_for_the_upright_rotation(k: int, rotation: int) -> None:
    assert imaging.orient(marked(k), upright_face) == (rotation, False)


def test_orient_without_faces_is_unsure() -> None:
    assert imaging.orient(marked(0), lambda _: []) == (0, True)


def test_orient_without_a_clear_winner_is_unsure() -> None:
    _, unsure = imaging.orient(marked(0), lambda img: [0.9] if img.shape[0] < img.shape[1] else [])
    assert unsure  # 0° and 180° tie


def test_yunet_weights_match_the_pin_and_load() -> None:
    assert hashlib.sha256(imaging.YUNET.read_bytes()).hexdigest() == imaging.YUNET_SHA256
    assert imaging.yunet_faces(np.full((240, 320, 3), 128, np.uint8)) == []


def split_page(client: TestClient, data: Path) -> list[Photo]:
    scan_id = add_scan(client, data, THREE)
    assert run_job(client, "scan_split", scan_id=scan_id)["status"] == "done"
    return photos(client, scan_id)


def test_cut_photos_are_unsure_without_faces(app_client: TestClient, data_dir: Path) -> None:
    rows = split_page(app_client, data_dir)
    assert all(p.orientation_unsure and p.rotation == 0 for p in rows)


def test_list_and_get_photos(app_client: TestClient, data_dir: Path) -> None:
    rows = split_page(app_client, data_dir)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.get_one(Photo, rows[2].id).status = "ready"
    body = app_client.get("/api/photos?status=review&limit=1").json()
    assert [p["id"] for p in body["items"]] == [rows[0].id]
    body = app_client.get(f"/api/photos?status=review&cursor={body['next_cursor']}").json()
    assert [p["id"] for p in body["items"]] == [rows[1].id] and body["next_cursor"] is None
    one = app_client.get(f"/api/photos/{rows[0].id}").json()
    assert (one["scan_id"], one["rotation"], one["orientation_unsure"]) == (
        rows[0].scan_id,
        0,
        True,
    )
    assert app_client.get("/api/photos/nope").json()["detail"] == "photo_not_found"


def test_rotation_is_stored_applied_and_kept_on_recut(
    app_client: TestClient, data_dir: Path
) -> None:
    photo = split_page(app_client, data_dir)[0]  # a landscape print
    url = f"/api/photos/{photo.id}"
    assert app_client.patch(url, json={"rotation": 45}).status_code == 422
    assert app_client.patch(url, json={"colour": 1}).status_code == 422
    body = app_client.patch(url, json={"rotation": 90}).json()
    assert (body["rotation"], body["orientation_unsure"]) == (90, False)
    for variant in ("preview", "original", "render"):
        res = app_client.get(f"{url}/image?variant={variant}")
        assert res.headers["content-type"] == "image/jpeg"
        img = pyvips.Image.new_from_buffer(res.content, "")
        assert img.height > img.width  # turned to portrait
    render = pyvips.Image.new_from_buffer(app_client.get(f"{url}/image?variant=render").content, "")
    assert abs(render.width - photo.rect["h"]) <= 1
    rect = {k: photo.rect[k] for k in ("cx", "cy", "w", "h", "angle")}
    res = app_client.put(
        f"/api/scans/{photo.scan_id}/rects", json={"rects": [{"id": photo.id, **rect}]}
    )
    assert wait_job(app_client, res.json()["id"])["status"] == "done"
    assert app_client.get(url).json()["rotation"] == 90


def test_export_carries_the_rotation(
    app_client: TestClient, data_dir: Path, tmp_path: Path
) -> None:
    photo = split_page(app_client, data_dir)[0]  # a landscape print
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s:
        p = s.get_one(Photo, photo.id)
        p.rotation = 90
        out = exports.export_file(data_dir, p, None, 90, tmp_path)
    img = pyvips.Image.new_from_file(str(out))
    assert (img.width, img.height, img.format) == (round(p.rect["h"]), round(p.rect["w"]), "uchar")


def test_ready_and_back(app_client: TestClient, data_dir: Path) -> None:
    a, b, c = split_page(app_client, data_dir)  # no date, place or names: never blocks
    url = f"/api/photos/{a.id}"
    assert app_client.patch(url, json={"status": "ready"}).json()["status"] == "ready"
    assert app_client.patch(url, json={"status": "review"}).json()["status"] == "review"
    assert app_client.patch(url, json={"status": "exported"}).status_code == 422
    assert app_client.patch(url, json={"status": "processing"}).status_code == 422
    res = app_client.patch("/api/photos", json={"ids": [a.id, b.id], "status": "ready"})
    assert [p["status"] for p in res.json()] == ["ready", "ready"]
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.get_one(Photo, c.id).status = "exported"
    res = app_client.patch(f"/api/photos/{c.id}", json={"status": "review"})
    assert res.status_code == 409 and res.json()["detail"] == "photo_exported"
    res = app_client.patch("/api/photos", json={"ids": [a.id, c.id], "status": "review"})
    assert res.json()["detail"] == "photo_exported"  # all or nothing
    assert app_client.get(url).json()["status"] == "ready"
    (data_dir / b.master_path).unlink()
    assert app_client.patch(f"/api/photos/{b.id}", json={"status": "review"}).status_code == 200
    res = app_client.patch(f"/api/photos/{b.id}", json={"status": "ready"})
    assert res.json()["detail"] == "photo_not_cut"
