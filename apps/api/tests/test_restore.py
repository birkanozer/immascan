import hashlib
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import embeddings, imaging, restore
from immascan_api.models import ExportHash, Job, Photo, Scan
from numpy.typing import NDArray
from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from test_faces import FIXTURE
from test_photos import split_page
from test_split import THREE, add_scan, photos, run_job

EMBED_MODEL = imaging.weights_file(embeddings.MODEL_FILE)
needs_embedding_model = pytest.mark.skipif(
    EMBED_MODEL is None, reason="embedding model missing: run scripts/dev_models.sh"
)


def idle(client: TestClient) -> None:
    """Wait until no job is queued or running."""
    engine: Engine = client.app.state.engine  # type: ignore[attr-defined]
    for _ in range(600):
        with Session(engine) as s:
            if not s.scalar(select(Job.id).where(Job.status.in_(("queued", "running")))):
                return
        time.sleep(0.05)
    raise AssertionError("jobs did not finish")


def row(client: TestClient, photo_id: str) -> Photo:
    engine: Engine = client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s:
        return s.get_one(Photo, photo_id)


def test_cut_photos_get_rendered(app_client: TestClient, data_dir: Path) -> None:
    rows = split_page(app_client, data_dir)
    idle(app_client)
    for p in rows:
        body = app_client.get(f"/api/photos/{p.id}").json()
        assert body["rendered"] and "render_path" not in body
        assert body["colour"]["strength"] == 100 and not body["colour"]["clahe"]  # decided
        assert body["dust"] == {"enabled": False, "approved": False, "method": "auto"} | {
            "mask": False
        }
        assert (data_dir / "photos" / p.id / "render.jpg").is_file()


def test_render_is_deterministic(app_client: TestClient, data_dir: Path) -> None:
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    first = (data_dir / row(app_client, photo.id).render_path).read_bytes()  # type: ignore[operator]
    a = restore.process(data_dir, row(app_client, photo.id)).numpy()
    b = restore.process(data_dir, row(app_client, photo.id)).numpy()
    assert a.dtype == np.uint8 and np.array_equal(a, b)
    assert app_client.patch(f"/api/photos/{photo.id}", json={"rotation": 0}).status_code == 200
    idle(app_client)
    assert (data_dir / row(app_client, photo.id).render_path).read_bytes() == first  # type: ignore[operator]


def test_settings_change_rerenders(app_client: TestClient, data_dir: Path) -> None:
    photo = split_page(app_client, data_dir)[0]  # a landscape print
    idle(app_client)
    url = f"/api/photos/{photo.id}"
    for bad in ({"strength": 101}, {"enabled": "x"}, {"gamma": 2}):
        assert app_client.patch(url, json={"colour": bad}).status_code == 422
    assert app_client.patch(url, json={"dust": {"method": "magic"}}).status_code == 422
    body = app_client.patch(url, json={"rotation": 90, "colour": {"strength": 40}}).json()
    assert not body["rendered"] and body["colour"]["strength"] == 40
    # until the job is done, every variant is still turned and built from the settings
    img = pyvips.Image.new_from_buffer(app_client.get(f"{url}/image?variant=preview").content, "")
    assert img.height > img.width
    idle(app_client)
    assert app_client.get(url).json()["rendered"]
    for variant in ("preview", "render"):
        res = app_client.get(f"{url}/image?variant={variant}")
        img = pyvips.Image.new_from_buffer(res.content, "")
        assert img.height > img.width


def test_render_jobs_coalesce(app_client: TestClient, data_dir: Path) -> None:
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        p = s.get_one(Photo, photo.id)
        restore.enqueue_render(s, p)
        restore.enqueue_render(s, p)
        s.flush()
        queued = s.scalars(select(Job).where(Job.kind == "photo_render", Job.status == "queued"))
        assert len(list(queued)) == 1


def test_recut_drops_render_and_dust(app_client: TestClient, data_dir: Path) -> None:
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    url = f"/api/photos/{photo.id}"
    app_client.patch(url, json={"dust": {"enabled": True}})
    idle(app_client)
    rect = {k: photo.rect[k] for k in ("cx", "cy", "w", "h", "angle")} | {"w": photo.rect["w"] - 40}
    app_client.put(f"/api/scans/{photo.scan_id}/rects", json={"rects": [{"id": photo.id, **rect}]})
    idle(app_client)
    body = app_client.get(url).json()
    assert body["rendered"] and not body["dust"]["enabled"]
    render = pyvips.Image.new_from_file(str(data_dir / "photos" / photo.id / "render.jpg"))
    assert abs(render.width - rect["w"]) <= 1


def scene(h: int = 600, w: int = 900) -> NDArray[np.float32]:
    """A test photo, float 0..1 RGB: sky and ground, a black-to-white ramp, colour patches."""
    rng = np.random.default_rng(1)
    img = np.zeros((h, w, 3), np.float32)
    img[:] = (0.35 + 0.4 * np.linspace(0, 1, h)[:, None, None]) * np.array([0.55, 0.7, 0.95])
    img[h // 2 :] = (0.45, 0.38, 0.3)
    for i in range(10):
        img[20:120, 40 + i * 80 : 110 + i * 80] = i / 9
    for i, c in enumerate([(0.85, 0.6, 0.5), (0.2, 0.5, 0.2), (0.7, 0.15, 0.15), (0.9, 0.8, 0.2)]):
        cv2.circle(img, (100 + i * 200, 380), 60, c, -1)
    return np.clip(img + rng.normal(0, 0.01, img.shape), 0, 1).astype(np.float32)


def restored(rgb: NDArray[np.float32]) -> NDArray[np.float32]:
    x = pyvips.Image.new_from_array(rgb).copy(interpretation="srgb")
    out = restore.apply_colour(x, restore.colour_params(rgb), clahe=False)
    return np.asarray(out.numpy() / 255, np.float32)


def delta_e(a: NDArray[np.float32], b: NDArray[np.float32]) -> float:
    """Mean CIE76 ΔE."""
    la, lb = (cv2.cvtColor(np.clip(v, 0, 1), cv2.COLOR_RGB2Lab) for v in (a, b))
    return float(np.linalg.norm(la - lb, axis=2).mean())


def test_colour_reverses_a_fade_with_a_yellow_cast() -> None:
    photo = scene()
    faded = (photo * [0.78, 0.72, 0.52] + [0.14, 0.12, 0.06]).astype(np.float32)
    assert delta_e(photo, faded) > 15
    assert delta_e(photo, restored(faded)) < 2


def test_colour_leaves_a_good_photo_nearly_alone() -> None:
    photo = scene()
    assert delta_e(photo, restored(photo)) < 1.5


def test_colour_whitens_a_yellowed_paper_border() -> None:
    photo = np.full((640, 940, 3), (0.93, 0.9, 0.72), np.float32)  # yellowed paper
    photo[20:-20, 20:-20] = scene()
    out = restored(photo)
    border = cv2.cvtColor(out[5:15, 300:600].copy(), cv2.COLOR_RGB2Lab)
    assert np.abs(border[..., 1:]).mean() < 4  # a and b near 0: neutral


def test_colour_settings_in_the_render(data_dir: Path) -> None:
    folder = data_dir / "photos" / "p"
    folder.mkdir(parents=True)
    faded = (scene() * [0.78, 0.72, 0.52] + [0.14, 0.12, 0.06]) * 65535
    cv2.imwrite(str(folder / "master.tif"), faded.astype(np.uint16)[..., ::-1])  # 16-bit
    photo = Photo(master_path="photos/p/master.tif", rotation=0)

    def out(**colour: object) -> NDArray[np.float32]:
        photo.colour = colour
        img = restore.process(data_dir, photo)
        assert (img.format, img.bands) == ("uchar", 3)
        return np.asarray(img.numpy() / 255, np.float32)

    plain = out(enabled=False)
    assert np.abs(plain * 65535 - faded).max() < 65535 / 255  # off: the master, rounded
    assert np.array_equal(out(strength=0), plain)
    full, half = out(), out(strength=50)
    assert delta_e(scene(), full) < 2
    assert np.abs(half - (plain + full) / 2).max() < 2 / 255
    assert delta_e(full, out(clahe=True)) > 0.5  # local contrast changes something
    cv2.imwrite(str(folder / "master.tif"), (scene()[..., 1] * 255).astype(np.uint8))  # grey
    assert out().shape[2] == 3


def specked(seed: int = 3) -> tuple[NDArray[np.uint8], list[tuple[int, int]]]:
    """The test scene at 1800x1200 with 60 dust specks (r 1-3 px, mostly darker than the
    picture, some black or white) and a hair; returns the image and the speck centres."""
    rng = np.random.default_rng(seed)
    img = (scene(1200, 1800) * 255).astype(np.uint8)
    clean = img.copy()
    centres = []
    for _ in range(60):
        x, y, r = int(rng.integers(20, 1780)), int(rng.integers(150, 1180)), int(rng.integers(1, 4))
        v = int(rng.choice([15, 240])) if rng.random() < 0.3 else int(clean[y, x].mean() * 0.4)
        cv2.circle(img, (x, y), r, (v, v, v), -1)
        centres.append((x, y))
    cv2.line(img, (300, 700), (420, 760), (30, 30, 30), 1)
    return img, centres


def test_dust_detection_finds_the_specks() -> None:
    img, centres = specked()
    mask = restore.detect_dust(img)
    recall = np.mean([mask[y, x] > 0 for x, y in centres])
    assert recall >= 0.9
    count = cv2.connectedComponents((mask > 0).astype(np.uint8))[0] - 1
    assert count <= 70  # 60 specks and the hair: hardly anything else
    clean = (scene(1200, 1800) * 255).astype(np.uint8)
    assert (restore.detect_dust(clean) > 0).sum() < 50  # a clean picture is left alone


def test_inpaint_changes_nothing_outside_the_mask() -> None:
    img, centres = specked()
    full = cv2.resize(img, (3600, 2400), interpolation=cv2.INTER_NEAREST)  # master at 2x
    mask = restore.detect_dust(img)
    out = restore.inpaint(full.copy(), mask, "telea")
    grown = cv2.dilate(
        cv2.resize(mask, (3600, 2400), interpolation=cv2.INTER_NEAREST), np.ones((5, 5))
    )
    assert np.array_equal(out[grown == 0], full[grown == 0])
    clean = cv2.resize((scene(1200, 1800) * 255).astype(np.uint8), (3600, 2400))
    hit = [(x, y) for x, y in centres if mask[y, x]]
    before = np.mean(
        [np.abs(full[2 * y, 2 * x].astype(int) - clean[2 * y, 2 * x]).mean() for x, y in hit]
    )
    after = np.mean(
        [np.abs(out[2 * y, 2 * x].astype(int) - clean[2 * y, 2 * x]).mean() for x, y in hit]
    )
    assert after < before / 4  # the specks are gone, not just changed


NO_MIGAN = "MI-GAN weights not fetched (scripts/dev_models.sh)"


@pytest.mark.skipif(imaging.weights_file(restore.MIGAN) is None, reason=NO_MIGAN)
def test_large_defects_go_to_migan() -> None:
    path = imaging.weights_file(restore.MIGAN)
    assert path and hashlib.sha256(path.read_bytes()).hexdigest() == restore.MIGAN_SHA256
    img = (scene(1200, 1800) * 255).astype(np.uint8)
    torn = img.copy()
    cv2.circle(torn, (900, 900), 30, (0, 0, 0), -1)  # a 60 px hole in the ground
    mask = np.zeros(img.shape[:2], np.uint8)
    cv2.circle(mask, (900, 900), 33, 255, -1)
    out = restore.inpaint(torn.copy(), mask, "auto")
    outside = cv2.dilate(mask, np.ones((3, 3))) == 0  # inpaint grows the mask by 1 px at 1:1
    assert np.array_equal(out[outside], torn[outside])
    assert np.abs(out[880:920, 880:920].astype(int) - img[880:920, 880:920]).mean() < 15


def test_dust_flow(app_client: TestClient, data_dir: Path) -> None:
    photo = split_page(app_client, data_dir)[0]  # a landscape print
    idle(app_client)
    master = data_dir / photo.master_path
    img, _ = specked()
    w, h = (
        pyvips.Image.new_from_file(str(master)).width,
        pyvips.Image.new_from_file(str(master)).height,
    )
    cv2.imwrite(str(master), cv2.resize(img, (w, h))[..., ::-1])  # a dusty master
    url = f"/api/photos/{photo.id}"
    assert app_client.get(f"{url}/dustmask").json()["detail"] == "dustmask_not_found"
    app_client.patch(
        url, json={"rotation": 90, "colour": {"enabled": False}, "dust": {"enabled": True}}
    )
    idle(app_client)
    body = app_client.get(url).json()
    assert body["dust"] == {"enabled": True, "approved": False, "method": "auto", "mask": True}
    res = app_client.get(f"{url}/dustmask")
    shown = pyvips.Image.new_from_buffer(res.content, "")
    assert res.headers["content-type"] == "image/png" and shown.height > shown.width  # turned
    plain = restore.process(data_dir, row(app_client, photo.id)).numpy()  # not approved yet
    put = f"{url}/dustmask"
    assert app_client.put(put, content=b"GIF89a").json()["detail"] == "dustmask_invalid"
    small = pyvips.Image.black(10, 10).pngsave_buffer()
    assert app_client.put(put, content=small).json()["detail"] == "dustmask_size"
    assert app_client.put(put, content=b"\x89PNG" + bytes(9 << 20)).status_code == 413
    edited = shown.numpy().copy()
    edited[:40, :40] = 255  # the user paints a corner
    assert (
        app_client.put(
            put, content=pyvips.Image.new_from_array(edited).pngsave_buffer()
        ).status_code
        == 204
    )
    idle(app_client)
    body = app_client.get(url).json()
    assert body["dust"]["approved"] and body["rendered"]
    fixed = restore.process(data_dir, row(app_client, photo.id)).numpy()
    mask = pyvips.Image.new_from_file(str(data_dir / "photos" / photo.id / "dustmask.png"))
    mask = mask.rot("d90").resize(fixed.shape[1] / mask.height, kernel="nearest").numpy()
    grown = cv2.dilate(mask[: fixed.shape[0], : fixed.shape[1]], np.ones((9, 9)))
    assert np.array_equal(fixed[grown == 0], plain[grown == 0])
    assert not np.array_equal(fixed, plain)


def test_hashes_match_a_rescan_and_not_another_picture() -> None:
    a = (scene(1200, 1800) * 255).astype(np.uint8)
    rescan = cv2.resize(a[6:-4, 9:-3], (1100, 730), interpolation=cv2.INTER_AREA)  # crop, dpi
    rescan = np.clip(rescan * [0.9, 0.95, 1.1] + 8, 0, 255).astype(np.uint8)  # other colour
    other = np.ascontiguousarray(a[:, ::-1])  # same content, mirrored: a different picture
    h = restore.hashes(a)
    assert all(len(v) == 16 for v in h)
    assert restore.distance(h[0], restore.hashes(rescan)[0]) <= restore.DUPLICATE
    assert restore.distance(h[0], restore.hashes(other)[0]) > restore.POSSIBLE


def test_duplicates_are_flagged(app_client: TestClient, data_dir: Path) -> None:
    first = split_page(app_client, data_dir)
    idle(app_client)
    assert all(app_client.get(f"/api/photos/{p.id}").json()["duplicate_of"] is None for p in first)
    again = split_page(app_client, data_dir)  # the same page scanned twice
    idle(app_client)
    for p, q in zip(first, again, strict=True):
        body = app_client.get(f"/api/photos/{q.id}").json()
        assert (body["duplicate_of"], body["duplicate_level"]) == (p.id, "duplicate")
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():  # the first scan was exported and cleaned up
        for p in first:
            row_ = s.get_one(Photo, p.id)
            s.add(ExportHash(phash=row_.phash, dhash=row_.dhash, label="x"))
            s.delete(row_)
    photo = again[0]
    app_client.patch(f"/api/photos/{photo.id}", json={"rotation": 0})  # re-render, re-hash
    idle(app_client)
    body = app_client.get(f"/api/photos/{photo.id}").json()
    with Session(engine) as s:
        hash_ids = set(s.scalars(select(ExportHash.id)))
    assert body["duplicate_of"] in hash_ids and body["duplicate_level"] == "duplicate"
    with Session(engine) as s, s.begin():
        s.get_one(Photo, photo.id).status = "exported"  # its own hash is not a duplicate
    app_client.patch(f"/api/photos/{photo.id}", json={"colour": {"strength": 60}})
    idle(app_client)
    assert app_client.get(f"/api/photos/{photo.id}").json()["duplicate_of"] != body["duplicate_of"]


def _unit(*xs: float) -> NDArray[np.float32]:
    v = np.zeros(384, np.float32)
    v[: len(xs)] = xs
    return v / np.linalg.norm(v)


def test_hash_or_embedding_decides_with_its_reason(app_client: TestClient, data_dir: Path) -> None:
    a, b, c = split_page(app_client, data_dir)
    idle(app_client)  # rendered without the embedding model (hidden in tests)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    model = embeddings.MODEL_ID
    with Session(engine) as s:
        pa, pb, pc = (s.get_one(Photo, p.id) for p in (a, b, c))
        pa.phash = pa.dhash = "0" * 16
        pb.phash = pb.dhash = "f" * 16  # hashes 64 bits apart: only the vectors can match
        pc.phash = pc.dhash = "00ff" * 4
        pa.embedding, pa.embedding_model = _unit(1).tobytes(), model
        pc.embedding, pc.embedding_model = _unit(0, 1).tobytes(), model
        s.flush()
        # b is a turned rescan of a: its third quarter turn matches a's upright vector
        turns = np.stack(
            [_unit(0, 0, 1), _unit(0, 0, 0, 1), _unit(0.97, 0.2), _unit(0, 0, 0, 0, 1)]
        )
        assert restore.find_duplicate(s, pb, turns) == (pa.id, "duplicate", "embedding")
        turns[2] = _unit(0.82, 0.57)  # cosine ~0.82
        assert restore.find_duplicate(s, pb, turns) == (pa.id, "possible", "embedding")
        turns[2] = _unit(0.5, 0.5)
        assert restore.find_duplicate(s, pb, turns) == (None, None, None)
        pa.embedding_model = "another-model"  # vectors of another model are never compared
        s.flush()
        assert restore.find_duplicate(s, pb, np.stack([_unit(1)] * 4)) == (None, None, None)
        pa.embedding_model = model
        pc.phash = pc.dhash = "0" * 15 + "1"  # a's hashes, 1 bit apart
        s.flush()
        pc.embedding = None  # without its own vector the stored one is used: none here
        assert restore.find_duplicate(s, pc) == (pa.id, "duplicate", "hash")
        assert restore.find_duplicate(s, pc, np.stack([_unit(1)] * 4)) == (
            pa.id,
            "duplicate",
            "both",
        )
        pc.phash = pc.dhash = "0" * 14 + "ff"  # 8 bits: "possible" by hash, same picture
        s.flush()
        assert restore.find_duplicate(s, pc, np.stack([_unit(1)] * 4)) == (
            pa.id,
            "duplicate",
            "both",
        )
        # a weak hash match loses to a strong vector match elsewhere
        pc.phash = pc.dhash = "0" * 14 + "ff"  # 8 bits: "possible" by hash
        s.flush()
        s.add(ExportHash(phash="1" * 16, dhash="1" * 16, embedding=_unit(0, 1).tobytes(),
                         embedding_model=model))  # fmt: skip
        s.flush()
        hit = restore.find_duplicate(s, pc, np.stack([_unit(0, 1)] * 4))
        assert hit[1:] == ("duplicate", "embedding") and hit[0] != pa.id
        s.rollback()


@needs_embedding_model
def test_embedding_finds_a_turned_cropped_recoloured_rescan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert EMBED_MODEL is not None
    monkeypatch.setenv("IMMASCAN_WEIGHTS_DIR", str(EMBED_MODEL.parent))
    rgb = cv2.imread(str(FIXTURE))[..., ::-1]
    h, w = rgb.shape[:2]
    rescan = rgb[h // 20 :, : w - w // 20]  # 5 % cropped off two sides
    rescan = np.clip(rescan * np.array([1.1, 1.0, 0.85]) + 12, 0, 255).astype(np.uint8)
    _, jpg = cv2.imencode(
        ".jpg", np.ascontiguousarray(np.rot90(rescan)), [cv2.IMWRITE_JPEG_QUALITY, 60]
    )
    rescan = cv2.imdecode(jpg, cv2.IMREAD_UNCHANGED)  # turned a quarter, recompressed
    original, again = embeddings.embed(np.ascontiguousarray(rgb)), embeddings.embed(rescan)
    assert original is not None and again is not None, "model does not match its pinned sha256"
    assert original.shape == (4, 384) and np.allclose(np.linalg.norm(original, axis=1), 1)
    assert (again @ original[0]).max() >= embeddings.DUPLICATE
    other = (scene(1200, 1800) * 255).astype(np.uint8)  # a different picture
    assert (embeddings.embed(other) @ original[0]).max() < embeddings.POSSIBLE  # type: ignore[union-attr]


@pytest.fixture
def embedding_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shows the embedding model again; request it before app_client (workers copy the env)."""
    assert EMBED_MODEL is not None
    monkeypatch.setenv("IMMASCAN_WEIGHTS_DIR", str(EMBED_MODEL.parent))


@needs_embedding_model
def test_render_stores_the_vector_and_a_rescan_matches_both_ways(
    embedding_model: None, app_client: TestClient, data_dir: Path
) -> None:
    first = split_page(app_client, data_dir)
    idle(app_client)
    again = split_page(app_client, data_dir)  # the same page scanned twice
    idle(app_client)
    for p, q in zip(first, again, strict=True):
        r = row(app_client, q.id)
        assert r.embedding_model == embeddings.MODEL_ID and r.embedding is not None
        assert len(r.embedding) == 384 * 4
        body = app_client.get(f"/api/photos/{q.id}").json()
        assert (body["duplicate_of"], body["duplicate_level"], body["duplicate_reason"]) == (
            p.id,
            "duplicate",
            "both",
        )
        assert "embedding" not in body


def test_a_diagonal_hair_is_not_sent_to_migan(monkeypatch: pytest.MonkeyPatch) -> None:
    img = (scene(1200, 1800) * 255).astype(np.uint8)
    mask = np.zeros(img.shape[:2], np.uint8)
    cv2.line(mask, (300, 700), (420, 760), 255, 3)  # 120 x 60 px box, 3 px thick
    monkeypatch.setattr(restore, "_migan_ok", lambda: True)
    monkeypatch.setattr(restore, "migan", lambda *_: pytest.fail("hair sent to MI-GAN"))
    restore.inpaint(img, mask, "auto")


def test_without_migan_weights_telea_fills_large_defects(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    monkeypatch.delenv("IMMASCAN_WEIGHTS_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))  # no dev cache either
    monkeypatch.setattr(restore, "migan", lambda *_: pytest.fail("no weights, no MI-GAN"))
    img = (scene(1200, 1800) * 255).astype(np.uint8)
    torn = img.copy()
    cv2.circle(torn, (900, 900), 30, (0, 0, 0), -1)
    mask = np.zeros(img.shape[:2], np.uint8)
    cv2.circle(mask, (900, 900), 33, 255, -1)
    out = restore.inpaint(torn.copy(), mask, "auto")
    assert out[900, 900].mean() > 30 and "missing" in caplog.text


def test_photos_without_a_render_get_one_at_start(data_dir: Path) -> None:
    from immascan_api.main import create_app

    with TestClient(create_app()) as c:
        c.headers["X-ImmaScan"] = "1"
        c.post("/api/setup", json={"password": "correct horse"})
        c.post("/api/login", json={"password": "correct horse"})
        plain, exported, broken = split_page(c, data_dir)
        idle(c)
        engine: Engine = c.app.state.engine  # type: ignore[attr-defined]
        with Session(engine) as s, s.begin():
            for p in (plain, exported, broken):
                s.get_one(Photo, p.id).render_path = None  # as if cut before renders existed
            s.get_one(Photo, exported.id).status = "exported"
            s.execute(update(Job).values(status="done"))
            s.add(Job(kind="photo_render", payload={"photo_id": broken.id}, status="failed"))
            # a render that was running when the process died: re-queued, not doubled
            s.add(Job(kind="photo_render", payload={"photo_id": plain.id}, status="running"))
        with Session(engine) as s:
            before = set(s.scalars(select(Job.id)))
    with TestClient(create_app()) as c:
        c.headers["X-ImmaScan"] = "1"
        c.post("/api/login", json={"password": "correct horse"})
        idle(c)
        assert row(c, plain.id).render_path
        assert not row(c, exported.id).render_path and not row(c, broken.id).render_path
        with Session(engine) as s:
            new = s.scalars(select(Job).where(Job.kind == "photo_render", Job.id.not_in(before)))
            assert not list(new)  # the crashed render was re-run, nothing else was queued


@needs_embedding_model
def test_photos_without_a_vector_get_one_at_start(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from immascan_api.main import create_app

    with TestClient(create_app()) as c:  # the model is hidden: rendered without vectors
        c.headers["X-ImmaScan"] = "1"
        c.post("/api/setup", json={"password": "correct horse"})
        c.post("/api/login", json={"password": "correct horse"})
        rows = split_page(c, data_dir)
        idle(c)
        assert all(row(c, p.id).embedding is None for p in rows)
    assert EMBED_MODEL is not None
    monkeypatch.setenv("IMMASCAN_WEIGHTS_DIR", str(EMBED_MODEL.parent))
    with TestClient(create_app()) as c:
        idle(c)
        assert all(row(c, p.id).embedding_model == embeddings.MODEL_ID for p in rows)


def test_a_rotation_renders_before_faces_are_searched(
    app_client: TestClient, data_dir: Path
) -> None:
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    app_client.patch(f"/api/photos/{photo.id}", json={"rotation": 90})
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s:
        kinds = list(
            s.scalars(
                select(Job.kind)
                .where(Job.payload["photo_id"].as_string() == photo.id, Job.status == "queued")
                .order_by(Job.id)
            )
        )
    assert kinds[:2] == ["photo_render", "photo_faces"]


def unfaded(kind: str) -> NDArray[np.float32]:
    """Prints that must keep their look with the default settings."""
    good = scene()
    grey = good.mean(2, keepdims=True)
    sky = np.zeros_like(good)
    sky[:300], sky[300:] = (0.45, 0.65, 0.95), (0.85, 0.75, 0.55)
    rng = np.random.default_rng(2)
    return np.asarray(
        {
            "good": good,
            "sepia": np.concatenate([grey + 0.04, grey * 0.86 + 0.03, grey * 0.66 + 0.02], 2),
            "low-key": good * 0.45,
            "dusk": good * [0.35, 0.45, 0.9],
            "sky over sand": sky + rng.normal(0, 0.02, sky.shape),
        }[kind].clip(0, 1),
        np.float32,
    )


def render_default(data_dir: Path, rgb: NDArray[np.float32]) -> tuple[bool, NDArray[np.float32]]:
    """(colour on by default, the photo as rendered) for a master with these pixels."""
    folder = data_dir / "photos" / "p"
    folder.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(folder / "master.tif"), (rgb * 255 + 0.5).astype(np.uint8)[..., ::-1])
    photo = Photo(master_path="photos/p/master.tif", rotation=0, colour=None)
    on = restore.auto_colour(restore.stats(data_dir, photo))["enabled"]
    return on, np.asarray(restore.process(data_dir, photo).numpy() / 255, np.float32)


@pytest.mark.parametrize("kind", ["good", "sepia", "low-key", "dusk", "sky over sand"])
def test_defaults_leave_an_unfaded_print_alone(data_dir: Path, kind: str) -> None:
    rgb = unfaded(kind)
    on, shown = render_default(data_dir, rgb)
    assert not on and delta_e(rgb, shown) < 2


def test_defaults_restore_a_faded_print(data_dir: Path) -> None:
    faded = (scene() * [0.85, 0.8, 0.62] + [0.1, 0.09, 0.05]).astype(np.float32)
    on, shown = render_default(data_dir, faded)
    assert on and delta_e(scene(), shown) < 2


def test_wrong_migan_weights_fall_back_to_telea(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    fake = tmp_path / restore.MIGAN
    fake.write_bytes(b"not the pinned weights")
    monkeypatch.setattr(imaging, "weights_file", lambda _: fake)
    monkeypatch.setattr(restore, "migan", lambda *_: pytest.fail("unpinned weights used"))
    img = (scene(1200, 1800) * 255).astype(np.uint8)
    mask = np.zeros(img.shape[:2], np.uint8)
    cv2.circle(mask, (900, 900), 33, 255, -1)
    restore.inpaint(img, mask, "auto")
    assert "not the pinned file" in caplog.text


def test_first_render_keeps_a_colour_set_meanwhile(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.get_one(Photo, photo.id).colour = None  # not decided yet
    chosen = {"enabled": True, "strength": 30, "clahe": True}
    stats = restore.stats

    def slow_stats(data: Path, p: Photo, adv: object = None) -> dict[str, object]:
        with Session(engine) as s, s.begin():  # the user's PATCH lands while stats run
            s.get_one(Photo, photo.id).colour = chosen
        return stats(data, p, adv)  # type: ignore[arg-type]

    monkeypatch.setattr(restore, "stats", slow_stats)
    restore.photo_render({"photo_id": photo.id})
    assert row(app_client, photo.id).colour == chosen


def test_a_mask_is_approved_only_once_it_exists(app_client: TestClient, data_dir: Path) -> None:
    photo = split_page(app_client, data_dir)[0]
    url = f"/api/photos/{photo.id}"
    res = app_client.patch(url, json={"dust": {"enabled": True, "approved": True}})
    assert res.status_code == 409 and res.json()["detail"] == "dustmask_not_found"


def faded_scan(client: TestClient, data: Path, auto_colour: bool | None) -> list[Photo]:
    """Split a badly faded page (yellowed, lifted blacks) whose scan carries `auto_colour`."""
    scan_id = add_scan(client, data, THREE[:1])
    engine: Engine = client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        scan = s.get_one(Scan, scan_id)
        scan.auto_colour = auto_colour
        img = cv2.imread(str(data / scan.path)).astype(np.float32) / 255  # BGR
        faded = img * [0.52, 0.72, 0.78] + [0.06, 0.12, 0.14]
        cv2.imwrite(str(data / scan.path), (faded * 255).astype(np.uint8))
    assert run_job(client, "scan_split", scan_id=scan_id)["status"] == "done"
    idle(client)
    return photos(client, scan_id)


def test_automatic_colour_is_off_by_default(app_client: TestClient, data_dir: Path) -> None:
    assert app_client.get("/api/settings/auto_colour").json() == {"enabled": False}
    [photo] = faded_scan(app_client, data_dir, None)
    assert photo.colour == restore.ColourIn(enabled=False).model_dump()  # faded, left alone
    assert app_client.get(f"/api/photos/{photo.id}").json()["colour"]["enabled"] is False


@pytest.mark.parametrize(
    ("setting", "scan_choice", "enabled"),
    [(False, None, False), (True, None, True), (False, True, True), (True, False, False)],
)
def test_scan_choice_beats_the_setting(
    app_client: TestClient, data_dir: Path, setting: bool, scan_choice: bool | None, enabled: bool
) -> None:
    assert app_client.put("/api/settings/auto_colour", json={"enabled": setting}).status_code == 200
    [photo] = faded_scan(app_client, data_dir, scan_choice)
    assert photo.colour is not None and photo.colour["enabled"] is enabled


def test_setting_is_validated(app_client: TestClient) -> None:
    assert app_client.put("/api/settings/auto_colour", json={"enabled": "x"}).status_code == 422
    assert app_client.put("/api/settings/auto_colour", json={"on": True}).status_code == 422


def advanced_params(**adv: float) -> dict[str, Any]:
    faded = scene() * [0.78, 0.72, 0.52] + [0.14, 0.12, 0.06]
    return restore.colour_params(faded.astype(np.float32), restore.AdvancedIn(**adv))


def test_advanced_values_override_the_computed_ones() -> None:
    auto = advanced_params()
    assert advanced_params() == auto  # nothing set: the automatic result, unchanged
    g = advanced_params(gamma_g=1.25)
    assert g["gamma"][1] == 1.25 and g["gamma"][0] == auto["gamma"][0]  # one channel only
    lv = advanced_params(l_black=12, l_white=88)
    assert lv["l"] == [12, 88] and lv["lo"] == auto["lo"]
    wide = advanced_params(black_pct=5, white_pct=95)
    assert (np.array(wide["lo"]) > np.array(auto["lo"])).all()  # a higher black point
    assert (np.array(wide["hi"]) < np.array(auto["hi"])).all()
    none = advanced_params(balance=0)
    assert none["gain"] == [1.0, 1.0, 1.0]
    half = advanced_params(balance=50)
    assert np.allclose(half["gain"], np.array(auto["gain"]) ** 0.5)


def test_advanced_values_change_the_render(data_dir: Path) -> None:
    folder = data_dir / "photos" / "p"
    folder.mkdir(parents=True)
    faded = (scene() * [0.78, 0.72, 0.52] + [0.14, 0.12, 0.06]) * 255
    cv2.imwrite(str(folder / "master.tif"), faded.astype(np.uint8)[..., ::-1])
    photo = Photo(master_path="photos/p/master.tif", rotation=0)

    def out(**adv: float) -> NDArray[np.float32]:
        photo.colour = {"enabled": True, "advanced": adv}
        return np.asarray(restore.process(data_dir, photo).numpy(), np.float32)

    auto = out()
    assert np.array_equal(auto, out())  # deterministic
    assert np.abs(out(gamma_g=1.4) - auto).mean() > 1  # a green gamma moves the picture
    assert np.abs(out(l_black=25, l_white=75) - auto).mean() > 1
    photo.colour = {"enabled": True, "clahe": True, "advanced": {"clahe_clip": 4}}
    strong = np.asarray(restore.process(data_dir, photo).numpy(), np.float32)
    photo.colour = {"enabled": True, "clahe": True, "advanced": {"clahe_clip": 0.5}}
    weak = np.asarray(restore.process(data_dir, photo).numpy(), np.float32)
    assert np.abs(strong - weak).mean() > 0.5  # the clip limit is used


@pytest.mark.parametrize(
    "bad",
    [
        {"black_pct": 11},
        {"white_pct": 80},
        {"balance": 101},
        {"gamma_r": 0.2},
        {"gamma_b": 2},
        {"l_black": 50},
        {"l_white": 50},
        {"clahe_clip": 9},
        {"unknown": 1},
        {"gamma_g": "x"},
    ],
)
def test_advanced_ranges_are_validated(
    app_client: TestClient, data_dir: Path, bad: dict[str, Any]
) -> None:
    photo = split_page(app_client, data_dir)[0]
    r = app_client.patch(f"/api/photos/{photo.id}", json={"colour": {"advanced": bad}})
    assert r.status_code == 422


def test_advanced_is_stored_rendered_and_auto_is_shown(
    app_client: TestClient, data_dir: Path
) -> None:
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    url = f"/api/photos/{photo.id}"
    auto = app_client.get(f"{url}/colour/auto").json()
    assert (auto["black_pct"], auto["white_pct"], auto["balance"], auto["clahe_clip"]) == (
        0.5,
        99.5,
        100,
        1.5,
    )
    assert len(auto["gamma"]) == 3 and auto["l_black"] < auto["l_white"]
    body = app_client.patch(
        url, json={"colour": {"enabled": True, "advanced": {"gamma_g": 1.3}}}
    ).json()
    assert body["colour"]["advanced"]["gamma_g"] == 1.3 and not body["rendered"]
    idle(app_client)
    assert app_client.get(url).json()["colour"]["advanced"]["gamma_g"] == 1.3
    assert app_client.get(f"{url}/colour/auto").json() == auto  # the defaults ignore overrides
    reset = app_client.patch(
        url, json={"colour": {"enabled": True}}
    ).json()  # sent whole: back to automatic
    assert reset["colour"]["advanced"]["gamma_g"] is None
    assert app_client.get("/api/photos/nope/colour/auto").status_code == 404
