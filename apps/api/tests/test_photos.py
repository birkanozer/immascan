import hashlib
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import exports, imaging, jobs, restore, split
from immascan_api.models import (
    Export,
    ExportTarget,
    FaceEmbedding,
    FaceSample,
    Job,
    Photo,
    PhotoFace,
    Scan,
)
from numpy.typing import NDArray
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from synthetic import Print
from test_cleanup import BOX, seed
from test_faces import FIXTURE
from test_photo_meta import add_photos
from test_split import THREE, add_scan, photos, run_job, wait_job


def upright_face(bgr: NDArray[np.uint8]) -> list[float]:
    """Stand-in detector: 'sees a face' when the red marker sits top-left (upright photo)."""
    h, w = bgr.shape[:2]
    return [0.9, 0.85] if bgr[: h // 4, : w // 4, 2].mean() > 200 else []


def marked(k: int) -> NDArray[np.uint8]:
    img = np.zeros((300, 400, 3), np.uint8)
    img[:110, :110] = (0, 0, 255)  # BGR red, top-left when upright
    return np.ascontiguousarray(np.rot90(img, -k))  # scanned turned k * 90° clockwise


def no_model(_: NDArray[np.uint8]) -> None:
    return None


def classifier(rotation: int, p: float) -> imaging.Classify:
    probs = np.full(4, (1 - p) / 3, np.float32)
    probs[rotation // 90] = p
    return lambda _: probs


@pytest.mark.parametrize(("k", "rotation"), [(0, 0), (1, 270), (2, 180), (3, 90)])
def test_orient_votes_for_the_upright_rotation(k: int, rotation: int) -> None:
    assert imaging.orient(marked(k), upright_face, no_model) == (rotation, False)


def test_orient_without_faces_is_unsure() -> None:
    assert imaging.orient(marked(0), lambda _: [], no_model) == (0, True)


def test_orient_without_a_clear_winner_is_unsure() -> None:
    two = lambda img: [0.9] if img.shape[0] < img.shape[1] else []  # noqa: E731
    _, unsure = imaging.orient(marked(0), two, no_model)
    assert unsure  # 0° and 180° tie


def test_without_clear_faces_the_classifier_decides() -> None:
    assert imaging.orient(marked(0), lambda _: [], classifier(270, 0.95)) == (270, False)
    assert imaging.orient(marked(0), lambda _: [], classifier(90, 0.6)) == (90, True)


def test_clear_faces_beat_the_classifier() -> None:
    assert imaging.orient(marked(1), upright_face, classifier(270, 0.95)) == (270, False)
    assert imaging.orient(marked(1), upright_face, classifier(270, 0.5)) == (270, False)
    # a confident classifier at odds with the faces: keep the faces' answer, ask the user
    assert imaging.orient(marked(1), upright_face, classifier(90, 0.95)) == (270, True)


ORIENT_MODEL = imaging.weights_file(imaging.ORIENT_MODEL)  # before the conftest hides it
needs_orient_model = pytest.mark.skipif(
    ORIENT_MODEL is None, reason="orientation model missing: run scripts/dev_models.sh"
)


@needs_orient_model
@pytest.mark.parametrize("k", range(4))
def test_orientation_model_finds_each_turn(k: int, monkeypatch: pytest.MonkeyPatch) -> None:
    assert ORIENT_MODEL is not None
    monkeypatch.setenv("IMMASCAN_WEIGHTS_DIR", str(ORIENT_MODEL.parent))
    upright = cv2.imread(str(FIXTURE))
    turned = np.ascontiguousarray(np.rot90(upright, k))  # k quarter turns counter-clockwise
    probs = imaging.orientation_probs(turned)
    assert probs is not None, "orientation model does not match its pinned sha256"
    assert int(probs.argmax()) * 90 == 90 * k  # turn it back clockwise by the same amount
    assert imaging.orient(turned, lambda _: []) == (90 * k, False)


ORIENT_HEAD = imaging.weights_file(imaging.ORIENT_HEAD)  # before the conftest hides it


@pytest.mark.skipif(
    ORIENT_HEAD is None, reason="orientation-v2 head missing: run scripts/dev_models.sh"
)
@pytest.mark.parametrize("k", range(4))
def test_orientation_v2_model_finds_each_turn(k: int, monkeypatch: pytest.MonkeyPatch) -> None:
    assert ORIENT_HEAD is not None
    monkeypatch.setenv("IMMASCAN_WEIGHTS_DIR", str(ORIENT_HEAD.parent))
    monkeypatch.setenv("IMMASCAN_ORIENTATION", "v2")
    monkeypatch.setattr(imaging, "ORIENT_MODEL", "absent")  # v2 or nothing
    turned = np.ascontiguousarray(np.rot90(cv2.imread(str(FIXTURE)), k))
    probs = imaging.orientation_probs(turned)
    assert probs is not None, "v2 head or DINOv2 weights do not match their pinned sha256"
    assert int(probs.argmax()) * 90 == 90 * k


def fake_tokens(x: NDArray[np.float32]) -> NDArray[np.float32]:
    """Stand-in DINOv2: CLS dimension 0 = how red the top-left corner is (upright marker)."""
    t = np.zeros((len(x), 261, 8), np.float32)
    t[:, 0, 0] = x[:, :40, :40, 0].mean((1, 2))  # RGB: channel 0 is red
    return t


def head_file(folder: Path) -> Path:
    """A v2 head that reads CLS dimension 0 only (w0: 17 x 8 rows, one score)."""
    w0 = np.zeros((17 * 8, 1), np.float32)
    w0[0] = 5
    np.savez(path := folder / imaging.ORIENT_HEAD, w0=w0, b0=np.zeros(1, np.float32))
    return path


@pytest.fixture
def v2_head(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A pinned v2 head in the weights dir, the stand-in backbone, IMMASCAN_ORIENTATION=v2."""
    from immascan_api import embeddings

    head = head_file(tmp_path)
    monkeypatch.setenv("IMMASCAN_WEIGHTS_DIR", str(tmp_path))
    monkeypatch.setenv("IMMASCAN_ORIENTATION", "v2")
    monkeypatch.setattr(
        imaging, "ORIENT_HEAD_SHA256", hashlib.sha256(head.read_bytes()).hexdigest()
    )
    monkeypatch.setattr(embeddings, "tokens", fake_tokens)
    return head


@pytest.mark.parametrize("k", range(4))
def test_orientation_v2_scores_the_turns(k: int, v2_head: Path) -> None:
    probs = imaging.orientation_probs(marked(k))  # turned k * 90° clockwise
    assert probs is not None and probs.shape == (4,) and abs(float(probs.sum()) - 1) < 1e-5
    assert int(probs.argmax()) == (4 - k) % 4 and probs.max() > 0.9  # turn it back
    assert imaging.orient(marked(k), lambda _: []) == ((360 - 90 * k) % 360, False)


def test_orientation_v2_only_when_asked(v2_head: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("IMMASCAN_ORIENTATION")
    assert imaging.orientation_probs(marked(1)) is None  # v1, absent here: faces only


def test_orientation_v2_off_pin_falls_back(v2_head: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(imaging, "ORIENT_HEAD_SHA256", "0" * 64)
    assert imaging.orientation_probs(marked(1)) is None  # v1, absent here: faces only


def test_tilted_upside_down_print_ends_upright_and_straight(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deskew first (the fine angle, from the cut), then the quarter turn: a print lying 4°
    off and upside down comes out with its dark sky on top and its horizon level."""

    def dark_top(bgr: NDArray[np.uint8]) -> NDArray[np.float32]:  # stand-in for the model
        tops = [np.rot90(bgr, -k)[: bgr.shape[0] // 5].mean() for k in range(4)]
        probs = np.zeros(4, np.float32)
        probs[int(np.argmin(tops))] = 1
        return probs

    monkeypatch.setattr(imaging, "orientation_probs", dark_top)
    print_ = Print(900, 1100, 1000, 700, angle=184, sky=40, seed=3)
    scan_id = add_scan(app_client, data_dir, [print_])
    split.scan_split({"scan_id": scan_id})  # in this process, so the stand-in is used
    (photo,) = photos(app_client, scan_id)
    assert (photo.rotation, photo.orientation_unsure) == (180, False)
    assert abs(photo.deskew_deg - 4) < 0.3  # angle in the rect frame: 184° = 4° + a half turn
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        shown = restore.process(data_dir, s.get_one(Photo, photo.id)).numpy()[..., :3]
    h, w = shown.shape[:2]
    grey = shown.mean(2)
    inner = grey[40 : h - 40, 40 : w - 40]  # inside the white border
    assert inner[: inner.shape[0] // 3].mean() < 60 < inner[-inner.shape[0] // 3 :].mean()
    # the sky's lower edge is level: the same row across the picture, not a 4° (~60 px) slope;
    # most columns, since a dark shape just below the sky lengthens a few
    edge = np.array([np.argmax(inner[:, x] > 90) for x in range(50, inner.shape[1] - 50, 25)])
    assert (abs(edge - np.median(edge)) <= 2).mean() > 0.6, edge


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
    for _ in range(600):  # the full render is there once the render job has run (409 before)
        if app_client.get(f"{url}/image?variant=render").status_code == 200:
            break
        time.sleep(0.05)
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
    # rotate through the API so any already-rendered 0° version is dropped and replaced
    assert app_client.patch(f"/api/photos/{photo.id}", json={"rotation": 90}).status_code == 200
    render_jobs = [
        j
        for j in app_client.get("/api/jobs", params={"kind": "photo_render"}).json()["items"]
        if j["payload"].get("photo_id") == photo.id
    ]
    assert render_jobs
    for j in render_jobs:
        assert wait_job(app_client, j["id"])["status"] == "done"
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    rendered_dir, fallback_dir = tmp_path / "rendered", tmp_path / "fallback"
    rendered_dir.mkdir()
    fallback_dir.mkdir()
    with Session(engine) as s:
        p = s.get_one(Photo, photo.id)
        assert p.render_path is not None
        rendered = exports.export_file(data_dir, p, None, 90, rendered_dir)
        p.render_path = None  # also cover the unrendered fallback (master + rotation)
        fallback = exports.export_file(data_dir, p, None, 90, fallback_dir)
    for out in (rendered, fallback):
        img = pyvips.Image.new_from_file(str(out))
        assert (img.width, img.height, img.format) == (
            round(photo.rect["h"]),
            round(photo.rect["w"]),
            "uchar",
        )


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


def test_delete_photo_keeps_named_samples_and_drops_unnamed(
    app_client: TestClient, data_dir: Path
) -> None:
    ids = seed(app_client, data_dir, status="review")
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        unnamed = FaceSample(crop_path="m/unnamed.jpg", source_photo_id=ids["photo"])
        s.add(unnamed)
        s.flush()
        s.add(PhotoFace(photo_id=ids["photo"], box=BOX, sample_id=unnamed.id))
    (data_dir / "m" / "unnamed.jpg").write_bytes(b"x")
    assert app_client.delete(f"/api/photos/{ids['photo']}").status_code == 204
    assert app_client.get(f"/api/photos/{ids['photo']}").status_code == 404
    for gone in ("scan.tif", "master.tif", "render.jpg", "unnamed.jpg"):
        assert not (data_dir / "m" / gone).exists()
    assert not (data_dir / "photos" / ids["photo"]).exists()
    assert (data_dir / "m" / "face.jpg").exists()  # the named sample's crop stays
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert [x.id for x in s.query(FaceSample)] == [ids["sample"]]
        assert s.query(FaceEmbedding).count() == 1 and s.query(Scan).count() == 0


def test_delete_is_refused_while_processing_or_exporting_and_all_or_nothing(
    app_client: TestClient,
) -> None:
    [a, busy, exporting] = add_photos(app_client, 3)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        for pid in (a, exporting):  # photos start as processing
            s.get_one(Photo, pid).status = "review"
        target = ExportTarget(kind="folder", name="t", config={})
        s.add(target)
        s.flush()
        s.add(Export(photo_id=exporting, target_id=target.id, status="failed"))
    for bad, code in ((busy, "photo_processing"), (exporting, "photo_export_open")):
        r = app_client.post("/api/photos/delete", json={"ids": [a, bad]})
        assert (r.status_code, r.json()["detail"]) == (409, code)
    assert app_client.post("/api/photos/delete", json={"ids": [a, "nope"]}).status_code == 404
    assert app_client.delete("/api/photos/nope").status_code == 404
    assert app_client.get(f"/api/photos/{a}").status_code == 200  # nothing was deleted
    assert app_client.post("/api/photos/delete", json={"ids": [a, a]}).status_code == 204
    assert app_client.get(f"/api/photos/{a}").status_code == 404


def test_delete_clears_duplicate_pointers_and_keeps_raw_scans_that_are_still_needed(
    app_client: TestClient, data_dir: Path
) -> None:
    ids = seed(app_client, data_dir, status="ready")
    (data_dir / "m" / "master2.tif").write_bytes(b"x")
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        first = s.get_one(Photo, ids["photo"])
        pair = Photo(scan_id=first.scan_id, index=1, rect={}, master_path="m/master2.tif")
        pair.status, pair.duplicate_of = "review", first.id
        pair.duplicate_level, pair.duplicate_reason = "likely", "hash"
        s.add(pair)
        s.flush()
        pair_id = pair.id
    assert app_client.delete(f"/api/photos/{ids['photo']}").status_code == 204  # a ready photo
    got = app_client.get(f"/api/photos/{pair_id}").json()
    assert (got["duplicate_of"], got["duplicate_level"], got["duplicate_reason"]) == (None,) * 3
    assert (data_dir / "m" / "scan.tif").exists()  # the scan still has a photo
    assert app_client.delete(f"/api/photos/{pair_id}").status_code == 204
    assert not (data_dir / "m" / "scan.tif").exists()  # its last photo went


def test_delete_keeps_the_raw_scan_of_a_photo_without_master(
    app_client: TestClient, data_dir: Path
) -> None:
    ids = seed(app_client, data_dir, status="review")
    (data_dir / "m" / "master.tif").unlink()  # never cut
    assert app_client.delete(f"/api/photos/{ids['photo']}").status_code == 204
    assert (data_dir / "m" / "scan.tif").exists()
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert s.query(Scan).count() == 1


def test_exported_photo_with_a_done_export_can_be_deleted_but_a_job_blocks_it(
    app_client: TestClient, data_dir: Path
) -> None:
    ids = seed(app_client, data_dir, status="exported")
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        target = ExportTarget(kind="folder", name="t", config={})
        s.add(target)
        s.flush()
        s.add(Export(photo_id=ids["photo"], target_id=target.id, status="done"))
        job = Job(
            kind="photo_render", payload={"photo_id": ids["photo"]}, status="running", owner="api:1"
        )
        s.add(job)
        s.flush()
        job_id = job.id
    r = app_client.delete(f"/api/photos/{ids['photo']}")
    assert (r.status_code, r.json()["detail"]) == (409, "photo_processing")  # a job is running
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.get_one(Job, job_id).status = "done"
    assert app_client.delete(f"/api/photos/{ids['photo']}").status_code == 204


def test_delete_is_refused_while_the_scan_is_re_cut(app_client: TestClient, data_dir: Path) -> None:
    ids = seed(app_client, data_dir, status="review")
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        scan_id = s.get_one(Photo, ids["photo"]).scan_id
        job = Job(kind="scan_crop", payload={"scan_id": scan_id})
        s.add(job)
        s.flush()
        job_id = job.id
    r = app_client.delete(f"/api/photos/{ids['photo']}")
    assert (r.status_code, r.json()["detail"]) == (409, "photo_processing")
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.get_one(Job, job_id).status = "done"
    assert app_client.delete(f"/api/photos/{ids['photo']}").status_code == 204


def test_delete_cancels_queued_photo_jobs_while_running_still_blocks(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "_claim", lambda *a: None)  # keep queued jobs queued (runner down)
    [a, b] = add_photos(app_client, 2)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        for pid in (a, b):
            s.get_one(Photo, pid).status = "review"
        a_face = Job(kind="photo_faces", payload={"photo_id": a})
        a_render = Job(kind="photo_render", payload={"photo_id": a})
        b_queued = Job(kind="photo_faces", payload={"photo_id": b})
        b_running = Job(
            kind="photo_render", payload={"photo_id": b}, status="running", owner="api:1"
        )
        s.add_all([a_face, a_render, b_queued, b_running])
        s.flush()
        a_face_id, a_render_id, b_queued_id = a_face.id, a_render.id, b_queued.id
    # all or nothing: b's running job refuses the batch without cancelling a's queued jobs
    r = app_client.post("/api/photos/delete", json={"ids": [a, b]})
    assert (r.status_code, r.json()["detail"]) == (409, "photo_processing")
    assert app_client.get(f"/api/jobs/{a_face_id}").json()["status"] == "queued"
    assert app_client.delete(f"/api/photos/{b}").json()["detail"] == "photo_processing"
    # deleting a cancels its own queued jobs and leaves b's queued job alone
    assert app_client.delete(f"/api/photos/{a}").status_code == 204
    assert app_client.get(f"/api/photos/{a}").status_code == 404
    for jid in (a_face_id, a_render_id):
        body = app_client.get(f"/api/jobs/{jid}").json()
        assert (body["status"], body["error"]) == ("failed", "cancelled")
        assert body["finished_at"] is not None
    assert app_client.post(f"/api/jobs/{a_face_id}/retry").json()["detail"] == "job_cancelled"
    assert app_client.get(f"/api/jobs/{b_queued_id}").json()["status"] == "queued"
