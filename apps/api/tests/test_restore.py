import hashlib
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import cleanup, embeddings, imaging, restore, split
from immascan_api.models import ExportHash, Job, Photo, PhotoOriginal, Scan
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
    for _ in range(2400):  # two minutes: the whole gate runs next to it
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
        path = row(app_client, p.id).render_path
        assert path and path.startswith(f"photos/{p.id}/versions/") and (data_dir / path).is_file()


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
    render = pyvips.Image.new_from_file(str(data_dir / str(row(app_client, photo.id).render_path)))
    assert abs(render.width - rect["w"]) <= 1
    # the versions of the old master went with it
    assert len(list(restore.versions_dir(data_dir, photo.id).iterdir())) == 1


def test_toggling_a_step_back_is_instant(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    url = f"/api/photos/{photo.id}"
    first = row(app_client, photo.id).render_path
    colour = app_client.get(url).json()["colour"]
    app_client.patch(url, json={"colour": colour | {"enabled": True, "strength": 40}})
    idle(app_client)
    assert row(app_client, photo.id).render_path != first
    back = app_client.patch(url, json={"colour": colour})
    assert back.json()["rendered"]  # served from the cache in the same answer
    assert row(app_client, photo.id).render_path == first
    idle(app_client)  # the queued job only refreshed hashes and the vector
    assert row(app_client, photo.id).render_path == first

    def no_render(*a: object) -> None:
        raise AssertionError("a cached version is not rendered again")

    monkeypatch.setattr(restore, "process", no_render)
    restore.photo_render({"photo_id": photo.id})
    assert row(app_client, photo.id).phash


def test_version_key_counts_only_what_changes_pixels(data_dir: Path) -> None:
    folder = data_dir / "photos" / "p"
    folder.mkdir(parents=True)
    cv2.imwrite(str(folder / "master.tif"), (scene() * 255).astype(np.uint8))
    photo = Photo(id="p", master_path="photos/p/master.tif", rotation=0)

    def key(rotation: int = 0, dust: dict[str, Any] | None = None, **colour: Any) -> str:
        photo.rotation, photo.colour, photo.dust = rotation, colour, dust
        return restore.version_key(data_dir, photo)

    assert key(enabled=False, strength=40) == key(enabled=False) == key(strength=0)
    assert key(advanced={"clahe_clip": 3}) == key()  # the limit counts only with CLAHE on
    assert key(clahe=True, advanced={"clahe_clip": 3}) != key(clahe=True)
    assert key(strength=40) != key() != key(rotation=90)
    assert key(dust={"enabled": True, "mask": True}) == key()  # no approved mask applied
    (folder / "dustmask.png").write_bytes(b"\x89PNG mask")
    approved = {"enabled": True, "approved": True, "mask": True}
    assert key(dust=approved) != key()
    assert key(dust=approved | {"method": "telea"}) != key(dust=approved)
    before = key()
    cv2.imwrite(str(folder / "master.tif"), (scene(500, 900) * 255).astype(np.uint8))  # re-cut
    assert key() != before


def test_versions_are_capped_and_the_current_one_is_kept(data_dir: Path) -> None:
    folder = restore.versions_dir(data_dir, "p")
    folder.mkdir(parents=True)
    files = [folder / f"{n:032x}.jpg" for n in range(9)]
    for n, f in enumerate(files):
        f.write_bytes(b"x")
        os.utime(f, (1000 + n, 1000 + n))
    stale, fresh = folder / "a.1.part", folder / "b.2.part"
    stale.write_bytes(b"x")
    os.utime(stale, (1000, 1000))
    fresh.write_bytes(b"x")
    legacy = data_dir / "photos" / "p" / "render.jpg"
    legacy.write_bytes(b"x")
    current = str(files[0].relative_to(data_dir))  # the oldest
    restore.prune_folder(data_dir, "p", current, 6)
    left = set(folder.iterdir())
    assert left == {files[0], *files[3:], fresh}  # the 6 newest + the current one + a live run
    assert not legacy.exists()
    restore.prune_folder(data_dir, "p", current, 0)
    assert set(folder.iterdir()) == {files[0], fresh}


def test_finished_photos_drop_old_versions_after_the_set_days(
    app_client: TestClient, data_dir: Path
) -> None:
    assert app_client.get("/api/settings/render_versions").json() == {"days": 5}
    assert app_client.put("/api/settings/render_versions", json={"days": 400}).status_code == 422
    assert app_client.put("/api/settings/render_versions", json={"days": 2}).json() == {"days": 2}
    rows = split_page(app_client, data_dir)
    idle(app_client)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.get_one(Photo, rows[0].id).status = "ready"
    for p in rows[:2]:
        (restore.versions_dir(data_dir, p.id) / f"{'0' * 32}.jpg").write_bytes(b"x")
    now = datetime.now(UTC)
    restore.prune_versions(data_dir, 2, now)  # just finished: kept
    assert len(list(restore.versions_dir(data_dir, rows[0].id).iterdir())) == 2
    restore.prune_versions(data_dir, 2, now + timedelta(days=3))
    ready = row(app_client, rows[0].id)
    assert [f.name for f in restore.versions_dir(data_dir, ready.id).iterdir()] == [
        Path(str(ready.render_path)).name
    ]
    assert len(list(restore.versions_dir(data_dir, rows[1].id).iterdir())) == 2  # in review


def test_pruning_keeps_what_the_row_points_at_now_and_goes_on_after_a_failure(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = split_page(app_client, data_dir)
    idle(app_client)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    newer = restore.versions_dir(data_dir, rows[0].id) / f"{'1' * 32}.jpg"
    newer.write_bytes(b"x")
    with Session(engine) as s:
        stale = s.get_one(Photo, rows[0].id)  # loaded before a render job moves the pointer
        with Session(engine) as other, other.begin():
            other.get_one(Photo, rows[0].id).render_path = str(newer.relative_to(data_dir))
        restore.prune(s, data_dir, stale.id, 0)
    assert [f.name for f in restore.versions_dir(data_dir, rows[0].id).iterdir()] == [newer.name]
    with Session(engine) as s, s.begin():
        for p in rows[:2]:
            s.get_one(Photo, p.id).status = "ready"
    for p in rows[:2]:
        (restore.versions_dir(data_dir, p.id) / f"{'0' * 32}.jpg").write_bytes(b"x")
    real = restore.prune_folder

    def flaky(data: Path, photo_id: str, current: str | None, keep: int) -> None:
        if photo_id == rows[0].id:
            raise OSError("disk")
        real(data, photo_id, current, keep)

    monkeypatch.setattr(restore, "prune_folder", flaky)
    restore.prune_versions(data_dir, 0, datetime.now(UTC) + timedelta(days=1))
    assert len(list(restore.versions_dir(data_dir, rows[1].id).iterdir())) == 1  # went on
    assert restore._mtime(data_dir / "gone.jpg") is None  # a vanished file is skipped


def test_a_render_of_a_photo_cleaned_up_meanwhile_leaves_nothing(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.get_one(Photo, photo.id).colour = {"strength": 30}  # a version not cached yet

    def cleaned_up(*a: object) -> None:  # the row goes while the render runs
        with Session(engine) as s, s.begin():
            s.execute(update(Photo).where(Photo.id == photo.id).values(status="exported"))
        with Session(engine) as s:
            cleanup.clear_photos(s, data_dir, [photo.id])
        return None

    monkeypatch.setattr(embeddings, "embed", cleaned_up)
    restore.photo_render({"photo_id": photo.id})
    assert not (data_dir / "photos" / photo.id).exists()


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
        photo.colour = {"enabled": True} | colour  # never {}: that renders the automatic pick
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


def in_one_patch(rgb: NDArray[np.uint8], mask: NDArray[np.uint8]) -> NDArray[np.uint8]:
    """`inpaint` as it was before it had tiles (v1.28)."""
    h, w = rgb.shape[:2]
    scale = w / mask.shape[1]
    count, labels, stats, _ = cv2.connectedComponentsWithStats((mask > 127).astype(np.uint8))
    grow = np.ones((2 * int(scale) + 1,) * 2, np.uint8)
    for i in range(1, count):
        x, y, bw, bh, _ = stats[i]
        x0, y0, x1, y1 = (round(v * scale) for v in (x, y, x + bw, y + bh))
        own = np.pad((labels[y : y + bh, x : x + bw] == i).astype(np.uint8), 1)
        thick = 2 * cv2.distanceTransform(own, cv2.DIST_L2, 3).max() * scale > restore.LARGE
        pad = max(16, 2 * max(x1 - x0, y1 - y0)) if thick else 16
        px0, py0, px1, py1 = max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)
        rows = np.minimum((np.arange(py0, py1) / scale).astype(int), mask.shape[0] - 1)
        cols = np.minimum((np.arange(px0, px1) / scale).astype(int), mask.shape[1] - 1)
        sub = (labels[np.ix_(rows, cols)] == i).astype(np.uint8)
        hole = cv2.dilate(sub, grow).astype(bool)
        patch = np.ascontiguousarray(rgb[py0:py1, px0:px1])
        if thick:
            rgb[py0:py1, px0:px1] = restore.migan(patch, hole)
        else:
            filled = cv2.inpaint(patch, hole.astype(np.uint8), 3, cv2.INPAINT_TELEA)
            rgb[py0:py1, px0:px1] = np.where(hole[..., None], filled, patch)
    return rgb


def torn_scene(*marks: tuple[Any, ...]) -> tuple[NDArray[np.uint8], NDArray[np.uint8]]:
    """The scene at 3600x2400 and a mask of half that size: circles (x, y, r), and lines
    (x0, y0, x1, y1, width)."""
    img = cv2.resize((scene(1200, 1800) * 255).astype(np.uint8), (3600, 2400))
    mask = np.zeros((1200, 1800), np.uint8)
    for m in marks:
        if len(m) == 3:
            cv2.circle(mask, m[:2], m[2], 255, -1)
        else:
            cv2.line(mask, m[:2], m[2:4], 255, m[4])
    big = cv2.resize(mask, (3600, 2400), interpolation=cv2.INTER_NEAREST) > 0
    return np.where(big[..., None], np.uint8(250), img).astype(np.uint8), mask


@pytest.fixture
def patches(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """The sizes that MI-GAN gets. Without its weights, a stand-in whose result depends on the
    whole patch."""
    sizes: list[tuple[int, int]] = []
    real = restore.migan if imaging.weights_file(restore.MIGAN) else None

    def migan(rgb: NDArray[np.uint8], hole: NDArray[np.bool_]) -> NDArray[np.uint8]:
        sizes.append(hole.shape)  # type: ignore[arg-type]
        if real:
            return real(rgb, hole)
        return np.where(hole[..., None], rgb[~hole].mean(0).astype(np.uint8), rgb)

    monkeypatch.setattr(restore, "migan", migan)
    monkeypatch.setattr(restore, "_migan_ok", lambda: True)
    return sizes


def test_small_defects_are_filled_as_before(patches: list[tuple[int, int]]) -> None:
    img, mask = torn_scene(
        (900, 900, 33), (8, 600, 20), (1795, 1195, 30), (700, 300, 50), (300, 300, 2),
        (300, 700, 420, 760, 2), (900, 200, 1380, 200, 2), (1200, 900, 1230, 960, 12),
    )  # fmt: skip
    old = in_one_patch(img.copy(), mask)
    assert len(patches) == 5
    assert np.array_equal(restore.inpaint(img.copy(), mask, "auto"), old)
    assert patches[5:] == patches[:5]


@pytest.mark.parametrize(
    "mark",
    [(100, 500, 1700, 560, 16), (900, 20, 930, 1180, 16), (100, 100, 1500, 1100, 16),
     (900, 600, 120), (900, 600, 300), (100, 100, 1500, 1100, 2)],
)  # fmt: skip
def test_a_long_defect_is_filled_in_bounded_patches(
    patches: list[tuple[int, int]], monkeypatch: pytest.MonkeyPatch, mark: tuple[int, ...]
) -> None:
    telea = cv2.inpaint

    def watched(patch: Any, *a: Any) -> Any:
        patches.append(patch.shape[:2])
        return telea(patch, *a)

    monkeypatch.setattr(cv2, "inpaint", watched)
    img, mask = torn_scene(mark)
    out = restore.inpaint(img.copy(), mask, "auto")
    assert patches and max(max(p) for p in patches) <= 1024
    hole = cv2.resize(mask, (3600, 2400), interpolation=cv2.INTER_NEAREST) > 0
    near = cv2.dilate(hole.astype(np.uint8), np.ones((5, 5))) > 0
    assert np.array_equal(out[~near], img[~near])
    assert (out[hole] != 250).any(1).mean() > 0.999  # filled; a fill may be white here and there


def test_the_parts_of_a_long_defect_leave_no_seams(monkeypatch: pytest.MonkeyPatch) -> None:
    def migan(rgb: NDArray[np.uint8], hole: NDArray[np.bool_]) -> NDArray[np.uint8]:
        """Grey, and as the real one: the edge of the hole is blended with what is there."""
        inner = cv2.erode(np.pad(hole.astype(np.uint8), 9), np.ones((9, 9)))[9:-9, 9:-9]
        part = cv2.blur(inner.astype(np.float32), (9, 9))[..., None]
        out: NDArray[np.uint8] = (part * 100 + (1 - part) * rgb).astype(np.uint8)
        return out

    monkeypatch.setattr(restore, "migan", migan)
    monkeypatch.setattr(restore, "_migan_ok", lambda: True)
    for mark in ((100, 500, 1700, 500, 40), (900, 100, 900, 1100, 40), (900, 600, 300)):
        img, mask = torn_scene(mark)
        out = restore.inpaint(img, mask, "auto")
        hole = cv2.resize(mask, (3600, 2400), interpolation=cv2.INTER_NEAREST)
        inside = cv2.erode(hole, np.ones((25, 25))) > 0
        assert (np.abs(out[inside].astype(int) - 100) <= 1).all()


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


def test_turned_hashes_match_a_turned_rescan_and_not_another_picture() -> None:
    a = (scene(1200, 1800) * 255).astype(np.uint8)
    up = restore.hashes(a)
    other = restore.turned_hashes(np.ascontiguousarray(a[:, ::-1]))  # mirrored: another picture
    for k in (1, 2, 3):
        turned = restore.turned_hashes(np.ascontiguousarray(np.rot90(a, k)))
        assert turned[0] == restore.hashes(np.ascontiguousarray(np.rot90(a, k)))  # upright first
        best = min((restore.distance(p, up[0]), restore.distance(d, up[1])) for p, d in turned)
        assert best[0] <= restore.DUPLICATE and best[1] <= restore.DHASH_AGREES
    assert min(restore.distance(p, up[0]) for p, _ in other) > restore.POSSIBLE


def test_duplicates_are_flagged(app_client: TestClient, data_dir: Path) -> None:
    first = split_page(app_client, data_dir)
    idle(app_client)
    assert all(app_client.get(f"/api/photos/{p.id}").json()["duplicate_of"] is None for p in first)
    again = split_page(app_client, data_dir)  # the same page scanned twice
    idle(app_client)
    for p, q in zip(first, again, strict=True):
        body = app_client.get(f"/api/photos/{q.id}").json()
        assert (body["duplicate_of"], body["duplicate_level"]) == (p.id, "duplicate")
    turned = again[1]  # the second copy turned a quarter: its hashes still meet the first's
    app_client.patch(f"/api/photos/{turned.id}", json={"rotation": 90})
    idle(app_client)
    body = app_client.get(f"/api/photos/{turned.id}").json()
    assert (body["duplicate_of"], body["duplicate_reason"]) == (first[1].id, "hash")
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


def test_photos_whose_look_changed_are_rendered_again_at_start(data_dir: Path) -> None:
    from immascan_api.main import create_app

    with TestClient(create_app()) as c:
        c.headers["X-ImmaScan"] = "1"
        c.post("/api/setup", json={"password": "correct horse"})
        c.post("/api/login", json={"password": "correct horse"})
        cast, same, *_ = split_page(c, data_dir)
        url = f"/api/photos/{cast.id}"
        c.patch(url, json={"colour": {"enabled": True, "preset": "cast"}})
        idle(c)
        engine: Engine = c.app.state.engine  # type: ignore[attr-defined]
        old = data_dir / "photos" / cast.id / "versions" / "0123456789abcdef0123456789abcdef.jpg"
        (data_dir / str(row(c, cast.id).render_path)).rename(old)  # as a v1.19 key named it
        kept = row(c, same.id).render_path
        with Session(engine) as s, s.begin():
            s.get_one(Photo, cast.id).render_path = str(old.relative_to(data_dir))
    with TestClient(create_app()) as c:
        idle(c)
        assert row(c, cast.id).render_path != str(old.relative_to(data_dir))
        assert row(c, same.id).render_path == kept  # its key still matches: left alone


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
    on = restore.auto_colour(restore.stats_copy(data_dir, photo))["enabled"]
    return on, np.asarray(restore.process(data_dir, photo).numpy() / 255, np.float32)


@pytest.mark.parametrize("kind", ["good", "sky over sand"])
def test_defaults_leave_an_unfaded_print_alone(data_dir: Path, kind: str) -> None:
    rgb = unfaded(kind)
    on, shown = render_default(data_dir, rgb)
    assert not on and delta_e(rgb, shown) < 2


def test_defaults_keep_a_sepia_print_s_tone(data_dir: Path) -> None:
    rgb = unfaded("sepia")  # Sepia, tone kept: only the lightness levels move

    def tone(x: NDArray[np.float32]) -> tuple[float, float]:
        lab = cv2.cvtColor(x, cv2.COLOR_RGB2Lab)
        a, b = lab[..., 1].mean(), lab[..., 2].mean()
        return float(np.degrees(np.arctan2(b, a))), float(np.hypot(a, b))

    on, shown = render_default(data_dir, rgb)
    (h0, c0), (h1, c1) = tone(rgb), tone(shown)
    assert on and abs(h1 - h0) < 8 and c1 > 0.7 * c0


@pytest.mark.parametrize("kind", ["low-key", "dusk"])
def test_defaults_never_lift_a_dark_scene(data_dir: Path, kind: str) -> None:
    """Dark prints get Faded colour, with the reason saying so: the Dark preset's midtone lift
    is never chosen automatically (user 2026-12-14). Its levels stretch still brightens a
    picture that has no light tones at all, as these synthetic ones."""
    pick = restore.pick_preset(unfaded(kind))
    assert (pick.preset, pick.reason, pick.keep_tone) == ("faded", "dark", False)
    rgb = unfaded(kind)
    colour = restore.ColourOut.model_validate(restore.auto_colour(rgb))
    assert colour.enabled and colour.preset == "faded"
    assert restore.colour_params(rgb, colour.advanced, colour.preset)["lift"] == 1


def test_defaults_restore_a_faded_print(data_dir: Path) -> None:
    faded = (scene() * [0.85, 0.8, 0.62] + [0.1, 0.09, 0.05]).astype(np.float32)
    on, shown = render_default(data_dir, faded)
    assert on and delta_e(scene(), shown) < 2


@pytest.mark.parametrize(("low", "side"), [("0", 900), ("1", 600)])
def test_low_memory_finds_dust_on_a_smaller_copy(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch, low: str, side: int
) -> None:
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    monkeypatch.setattr(restore, "MASK_LONG_SIDE", 900)
    monkeypatch.setattr(restore, "MASK_LEAN_SIDE", 600)
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", low)
    restore.photo_dust({"photo_id": photo.id})
    mask = pyvips.Image.new_from_file(str(restore.mask_path(data_dir, photo)))
    assert max(mask.width, mask.height) == side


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
    stats_copy = restore.stats_copy

    def slow_stats(data: Path, p: Photo) -> NDArray[np.float32]:
        with Session(engine) as s, s.begin():  # the user's PATCH lands while stats run
            s.get_one(Photo, photo.id).colour = chosen
        return stats_copy(data, p)

    monkeypatch.setattr(restore, "stats_copy", slow_stats)
    restore.photo_render({"photo_id": photo.id})
    assert row(app_client, photo.id).colour == chosen


def test_a_mask_is_approved_only_once_it_exists(app_client: TestClient, data_dir: Path) -> None:
    photo = split_page(app_client, data_dir)[0]
    url = f"/api/photos/{photo.id}"
    res = app_client.patch(url, json={"dust": {"enabled": True, "approved": True}})
    assert res.status_code == 409 and res.json()["detail"] == "dustmask_not_found"


def test_auto_dust_before_its_mask_can_be_changed_or_turned_off(
    app_client: TestClient, data_dir: Path
) -> None:
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    url = f"/api/photos/{photo.id}"

    def auto_dust_without_mask() -> None:
        with Session(engine) as s, s.begin():
            s.get_one(Photo, photo.id).dust = {"enabled": True, "approved": True, "method": "auto"}

    auto_dust_without_mask()
    res = app_client.patch(url, json={"dust": {"enabled": False, "approved": True}})
    assert res.status_code == 200 and not res.json()["dust"]["enabled"]
    auto_dust_without_mask()
    res = app_client.patch(url, json={"dust": {"approved": True, "method": "telea"}})
    assert res.status_code == 200 and res.json()["dust"]["method"] == "telea"
    with Session(engine) as s, s.begin():
        s.get_one(Photo, photo.id).dust = {"enabled": True, "approved": False}
    res = app_client.patch(url, json={"dust": {"approved": True}})  # a fresh approval needs a mask
    assert res.status_code == 409


def faded_scan(
    client: TestClient, data: Path, auto_colour: bool | None, album_id: str | None = None
) -> list[Photo]:
    """Split a badly faded page (yellowed, lifted blacks) whose scan carries `auto_colour`."""
    scan_id = add_scan(client, data, THREE[:1])
    engine: Engine = client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        scan = s.get_one(Scan, scan_id)
        scan.auto_colour, scan.album_id = auto_colour, album_id
        img = cv2.imread(str(data / scan.path)).astype(np.float32) / 255  # BGR
        faded = img * [0.52, 0.72, 0.78] + [0.06, 0.12, 0.14]
        cv2.imwrite(str(data / scan.path), (faded * 255).astype(np.uint8))
    assert run_job(client, "scan_split", scan_id=scan_id)["status"] == "done"
    idle(client)
    return photos(client, scan_id)


def test_automatic_colour_is_off_by_default(app_client: TestClient, data_dir: Path) -> None:
    off = {"enabled": False, "preset": "auto", "keep_tone": "preset"}
    assert app_client.get("/api/settings/auto_colour").json() == off
    [photo] = faded_scan(app_client, data_dir, None)
    assert photo.colour == restore.ColourOut(enabled=False).model_dump()  # faded, left alone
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


def test_keep_tone_setting_is_validated_and_stored(app_client: TestClient) -> None:
    assert app_client.get("/api/settings/auto_colour").json()["keep_tone"] == "preset"
    body = {"enabled": False, "preset": "auto", "keep_tone": "always"}
    assert app_client.put("/api/settings/auto_colour", json=body).json() == body
    assert app_client.get("/api/settings/auto_colour").json() == body
    assert (
        app_client.put("/api/settings/auto_colour", json={**body, "keep_tone": "x"}).status_code
        == 422
    )
    # an older client sends no keep_tone: the stored one stays, and the answer shows it
    old = app_client.put("/api/settings/auto_colour", json={"enabled": True, "preset": "bw"})
    assert old.json() == {"enabled": True, "preset": "bw", "keep_tone": "always"}
    assert app_client.get("/api/settings/auto_colour").json()["keep_tone"] == "always"


@pytest.mark.parametrize(("tone", "kept"), [("preset", True), ("always", True), ("never", False)])
def test_tone_default_on_the_automatic_pick(tone: str, kept: bool) -> None:
    got = restore.auto_colour(unfaded("sepia"), tone)  # type: ignore[arg-type]
    assert got["preset"] == "sepia" and got["keep_tone"] is kept
    assert got["pick"]["keep_tone"] is True  # the measurement itself is not changed
    assert restore.auto_colour(unfaded("good"), "always")["keep_tone"] is True
    assert restore.auto_colour(unfaded("good"), "preset")["keep_tone"] is None


@pytest.mark.parametrize(
    ("auto_on", "preset"),
    [(False, "auto"), (True, "bw"), (True, "auto")],
    ids=["off", "fixed", "pick"],
)
@pytest.mark.parametrize(
    ("setting", "album", "expect"),
    [
        (None, None, None),
        ("always", None, True),
        ("never", None, False),
        ("always", "never", False),
        ("never", "always", True),
        ("never", "preset", None),  # the album's "preset" is a choice too: it beats the global
        (None, "always", True),
    ],
)
def test_keep_tone_default_reaches_every_new_photo(
    app_client: TestClient,
    data_dir: Path,
    auto_on: bool,
    preset: str,
    setting: str | None,
    album: str | None,
    expect: bool | None,
) -> None:
    put = {"enabled": auto_on, "preset": preset, "keep_tone": setting or "preset"}
    assert app_client.put("/api/settings/auto_colour", json=put).status_code == 200
    album_id = None
    if album:
        r = app_client.post("/api/albums", json={"name": "A", "presets": {"keep_tone": album}})
        album_id = r.json()["id"]
    [photo] = faded_scan(app_client, data_dir, None, album_id)
    assert photo.colour is not None and photo.colour["keep_tone"] is expect
    # stored once: a later settings change leaves the photo alone
    app_client.put("/api/settings/auto_colour", json={**put, "keep_tone": "never"})
    assert row(app_client, photo.id).colour["keep_tone"] is expect  # type: ignore[index]


@pytest.mark.parametrize("on", [False, True])
def test_automatic_dust_setting(app_client: TestClient, data_dir: Path, on: bool) -> None:
    assert app_client.get("/api/settings/auto_dust").json() == {"enabled": False}
    assert app_client.put("/api/settings/auto_dust", json={"enabled": on}).json() == {"enabled": on}
    [photo] = faded_scan(app_client, data_dir, None)
    dust = app_client.get(f"/api/photos/{photo.id}").json()["dust"]
    # on: removal starts applied and the detection job (run by `idle`) has saved the mask
    assert (dust["enabled"], dust["approved"], dust["mask"]) == (on, on, on)
    assert app_client.put("/api/settings/auto_dust", json={"on": True}).status_code == 422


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
        {"lift": 0.4},
        {"lift": 1.1},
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


def test_full_render_variant_serves_the_stored_file_or_409(
    app_client: TestClient, data_dir: Path
) -> None:
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    path = data_dir / str(row(app_client, photo.id).render_path)
    url = f"/api/photos/{photo.id}/image"
    res = app_client.get(url, params={"variant": "render"})
    assert res.status_code == 200 and res.headers["content-type"] == "image/jpeg"
    assert res.headers["cache-control"] == "private, max-age=31536000"
    assert res.content == path.read_bytes()  # as stored: no second encode
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.get_one(Photo, photo.id).render_path = None
    res = app_client.get(url, params={"variant": "render"})  # never the pipeline in a request
    assert (res.status_code, res.json()["detail"]) == (409, "render_pending")
    with Session(engine) as s, s.begin():
        s.get_one(Photo, photo.id).render_path = f"photos/{photo.id}/versions/gone.jpg"
    res = app_client.get(url, params={"variant": "render"})  # the file went: 409, not 500
    assert (res.status_code, res.json()["detail"]) == (409, "render_pending")


def trilinear(table: NDArray[np.uint8], img: NDArray[np.uint8]) -> NDArray[np.float32]:
    """What the browser does with the table (lib/lut.ts): trilinear lookup of 8-bit colours."""
    n = table.shape[0]
    x = img.astype(np.float32) * (n - 1) / 255
    i0 = np.minimum(np.floor(x).astype(int), n - 2)
    f = x - i0
    out = np.zeros(img.shape, np.float32)
    for corner in np.ndindex(2, 2, 2):
        w = np.prod([f[..., c] if d else 1 - f[..., c] for c, d in enumerate(corner)], axis=0)
        idx = tuple(i0[..., c] + d for c, d in enumerate(corner))
        out += w[..., None] * table[idx]
    return out


ON = {"enabled": True}


@pytest.mark.parametrize(
    ("colour", "paper"),
    [
        ({}, False),
        ({"strength": 60}, False),
        ({"advanced": {"black_pct": 3, "gamma_r": 1.3, "l_white": 80}}, False),
        ({}, True),  # a yellowed border: the neutral balance gain is in the table too
        ({"advanced": {"balance": 50}}, True),
        ({"preset": "dark"}, False),  # an underexposed print: its stretch alone (lift 1, m25)
        ({"preset": "sepia"}, False),  # tone kept: chroma shrinks per pixel at the ends
        ({"preset": "bw"}, False),
        ({"preset": "cast", "keep_tone": True}, False),
        ({"advanced": {"lift": 0.5}}, False),  # the strongest manual lift, on Faded
        ({"advanced": {"lift": 0.7}}, False),
        ({"preset": "dark", "advanced": {"lift": 0.5}}, False),
    ],
)
def test_preview_table_matches_the_render(
    data_dir: Path, colour: dict[str, Any], paper: bool
) -> None:
    """The browser's live preview (the server's table at full strength, looked up trilinearly,
    blended by the strength) equals the saved render within a few levels at the clamp knees."""
    folder = data_dir / "photos" / "p"
    folder.mkdir(parents=True)
    rgb = scene() * [0.78, 0.72, 0.52] + [0.14, 0.12, 0.06]
    if colour.get("preset") == "dark":
        rgb = scene() * 0.3  # the darkest tones carry the steepest part of the lift
    if colour.get("preset") == "sepia":
        g = scene().mean(2, keepdims=True) * 0.6 + 0.25
        rgb = np.concatenate([g + 0.04, g * 0.86 + 0.03, g * 0.66 + 0.02], 2).clip(0, 1)
    if paper:
        rgb = np.full((640, 940, 3), (0.93, 0.9, 0.72), np.float32)
        rgb[20:-20, 20:-20] = scene()
    master = (rgb * 255).astype(np.uint8)
    cv2.imwrite(str(folder / "master.tif"), master[..., ::-1])
    # never {}: an empty colour is "not decided yet", which renders the automatic pick
    photo = Photo(id="p", master_path="photos/p/master.tif", rotation=0, colour=colour | ON)
    render = restore.process(data_dir, photo).numpy().astype(np.float32)
    c = restore.ColourIn.model_validate(colour)
    params = restore.stats(data_dir, photo, c)
    n = restore.lut_size(params)  # what the endpoint sends: finer for the Dark lift
    table = restore.colour_lut(c.model_copy(update={"strength": 100}), params, n)
    assert table.shape == (n,) * 3 + (3,)
    if paper:
        assert max(restore.stats(data_dir, photo)["gain"]) > 1  # the balance step is exercised
    s = c.strength / 100
    preview = np.clip(np.round(master * (1 - s) + trilinear(table, master) * s), 0, 255)
    diff = np.abs(render - preview)
    assert diff.mean() < 0.5 and np.percentile(diff, 99) <= 2 and diff.max() <= 4


@pytest.mark.parametrize(("setting", "sent", "saved"), [
    ("always", None, True), ("always", False, False), ("never", None, False),
    ("never", True, True), ("preset", None, None),
])  # fmt: skip
def test_preset_switch_keeps_the_tone_default(
    app_client: TestClient, data_dir: Path, setting: str, sent: bool | None, saved: bool | None
) -> None:
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    put = {"enabled": False, "preset": "auto", "keep_tone": setting}
    assert app_client.put("/api/settings/auto_colour", json=put).status_code == 200
    colour = {"enabled": True, "preset": "bw", "keep_tone": sent}  # a switch sends null
    url = f"/api/photos/{photo.id}"
    got = app_client.patch(url, json={"colour": colour}).json()["colour"]
    assert got["keep_tone"] is saved
    # the previews resolve it the same way
    auto = app_client.get(
        f"{url}/colour/auto",
        params={"preset": "bw"} | ({} if sent is None else {"keep_tone": sent}),
    )
    assert (auto.json()["balance"] == 0) is bool(saved)
    resolved = restore.ColourIn(**{**colour, "keep_tone": saved})
    params = restore.stats(data_dir, row(app_client, photo.id), resolved)
    lut = restore.colour_lut(resolved, params, restore.lut_size(params))
    res = app_client.post(f"{url}/colour/lut", json=colour)
    assert np.frombuffer(res.content, np.uint8).tobytes() == lut.tobytes()


def test_preview_table_endpoint(app_client: TestClient, data_dir: Path) -> None:
    photo = split_page(app_client, data_dir)[0]
    url = f"/api/photos/{photo.id}/colour/lut"
    res = app_client.post(url, json={"enabled": True, "clahe": True})
    n = restore.LUT_SIZE
    assert res.status_code == 200 and res.headers["x-lut-size"] == str(n)
    assert len(res.content) == n**3 * 3
    off = np.frombuffer(app_client.post(url, json={"enabled": False}).content, np.uint8)
    axis = np.floor(np.linspace(0, 255, n) + 0.5).astype(np.uint8)  # rounded like the render
    assert np.array_equal(off.reshape(n, n, n, 3)[:, 0, 0, 0], axis)  # off: the identity
    assert app_client.post(url, json={"strength": 101}).status_code == 422
    assert app_client.post("/api/photos/nope/colour/lut", json={}).status_code == 404
    before = app_client.get(f"/api/photos/{photo.id}").json()["colour"]
    app_client.post(url, json={"enabled": True, "strength": 30})
    assert app_client.get(f"/api/photos/{photo.id}").json()["colour"] == before  # nothing saved


def test_colour_preview_matches_full_render_with_clahe(
    app_client: TestClient, data_dir: Path
) -> None:
    """CLAHE runs on the preview-sized master rather than full resolution: compare against the
    real full-res render downscaled to the same size, with rotation and strength applied."""
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    # Larger than PHOTO_PREVIEW_LONG_SIDE so CLAHE runs at two different resolutions.
    big = cv2.resize(scene(), (3000, 2000), interpolation=cv2.INTER_CUBIC)
    faded = np.clip(big * [0.78, 0.72, 0.52] + [0.14, 0.12, 0.06], 0, 1) * 255
    master = data_dir / photo.master_path
    pyvips.Image.new_from_array(faded.astype(np.uint8)).copy(interpretation="srgb").tiffsave(
        str(master), compression="deflate", predictor="horizontal", tile=True
    )
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    colour = {"enabled": True, "clahe": True, "strength": 80}
    with Session(engine) as s, s.begin():
        p = s.get_one(Photo, photo.id)
        p.rotation, p.colour, p.render_path = 90, colour, None

    url = f"/api/photos/{photo.id}/colour/preview"
    res = app_client.post(url, json=colour)
    assert res.status_code == 200
    assert res.headers["content-type"] == "image/jpeg"
    assert res.headers["cache-control"] == "no-store"
    shown = pyvips.Image.new_from_buffer(res.content, "")
    assert max(shown.width, shown.height) == split.PHOTO_PREVIEW_LONG_SIDE
    assert shown.height > shown.width  # 90° rotation of the 3000x2000 landscape master

    full = imaging.render(data_dir, row(app_client, photo.id))
    assert max(full.width, full.height) == 3000
    full_small = full.resize(split.PHOTO_PREVIEW_LONG_SIDE / max(full.width, full.height))
    assert (full_small.width, full_small.height) == (shown.width, shown.height)
    diff = np.abs(shown.numpy().astype(np.float32) - full_small.numpy().astype(np.float32))
    # CLAHE tile histograms depend slightly on resolution (~0.8 levels raw) and the endpoint
    # returns Q=90 JPEG (~1.7 mean abs levels total on 0..255); allow 2.5.
    assert diff.mean() < 2.5

    off = pyvips.Image.new_from_buffer(
        app_client.post(url, json=colour | {"clahe": False}).content, ""
    )
    assert np.abs(shown.numpy().astype(np.float32) - off.numpy().astype(np.float32)).mean() > 2.0


def test_colour_preview_endpoint(app_client: TestClient, data_dir: Path) -> None:
    photo = split_page(app_client, data_dir)[0]
    idle(app_client)
    url = f"/api/photos/{photo.id}/colour/preview"

    missing = app_client.post("/api/photos/nope/colour/preview", json={})
    assert missing.status_code == 404 and missing.json()["detail"] == "photo_not_found"
    assert app_client.post(url, json={"strength": 101}).status_code == 422
    assert app_client.post(url, json={"bogus": 1}).status_code == 422

    # PhotoOut exposes crop rect so the client can detect crop changes without an angle change.
    meta = app_client.get(f"/api/photos/{photo.id}").json()
    assert set(meta["rect"]) == set(split.RECT_KEYS)

    # enabled=False and strength=0 both pass through the un-corrected master preview identically.
    off_disabled = app_client.post(url, json={"enabled": False, "clahe": True, "strength": 80})
    off_zero = app_client.post(url, json={"enabled": True, "clahe": True, "strength": 0})
    assert off_disabled.status_code == 200 and off_zero.status_code == 200
    assert off_disabled.content == off_zero.content

    # advanced.clahe_clip override and pick pass-through are accepted like /colour/lut.
    clip_low = app_client.post(
        url, json={"enabled": True, "clahe": True, "advanced": {"clahe_clip": 0.5}, "pick": None}
    )
    clip_high = app_client.post(
        url, json={"enabled": True, "clahe": True, "advanced": {"clahe_clip": 5.0}}
    )
    assert clip_low.status_code == 200 and clip_high.status_code == 200
    assert clip_low.content != clip_high.content

    # Null keep_tone resolves through with_tone (setting 'always' -> keep_tone=True) like LUT.
    put = {"enabled": False, "preset": "auto", "keep_tone": "always"}
    assert app_client.put("/api/settings/auto_colour", json=put).status_code == 200
    res_null = app_client.post(url, json={"enabled": True, "preset": "bw", "keep_tone": None})
    res_true = app_client.post(url, json={"enabled": True, "preset": "bw", "keep_tone": True})
    res_false = app_client.post(url, json={"enabled": True, "preset": "bw", "keep_tone": False})
    assert res_null.status_code == 200
    assert res_null.headers["content-type"] == "image/jpeg"
    assert res_null.headers["cache-control"] == "no-store"
    assert res_null.content == res_true.content
    assert res_null.content != res_false.content

    # Preview does not persist colour settings or queue a render job.
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    before_colour = app_client.get(f"/api/photos/{photo.id}").json()["colour"]
    with Session(engine) as s:
        before_jobs = len(list(s.scalars(select(Job.id).where(Job.kind == "photo_render"))))
    res = app_client.post(url, json={"enabled": True, "strength": 30, "clahe": True})
    assert res.status_code == 200
    assert app_client.get(f"/api/photos/{photo.id}").json()["colour"] == before_colour
    with Session(engine) as s:
        after_jobs = len(list(s.scalars(select(Job.id).where(Job.kind == "photo_render"))))
    assert after_jobs == before_jobs

    # Uncut photo (empty master_path) and missing master file on disk both return 404.
    with Session(engine) as s, s.begin():
        uncut = Photo(scan_id=photo.scan_id, index=9, rect={}, master_path="")
        s.add(uncut)
        s.flush()
        uncut_id = uncut.id
    res_uncut = app_client.post(f"/api/photos/{uncut_id}/colour/preview", json={})
    assert res_uncut.status_code == 404 and res_uncut.json()["detail"] == "photo_not_found"

    (data_dir / photo.master_path).unlink()
    res_gone = app_client.post(url, json={})
    assert res_gone.status_code == 404 and res_gone.json()["detail"] == "photo_not_found"


@pytest.mark.parametrize(
    ("colour", "dust", "want"),
    [
        ({"enabled": False}, None, True),
        ({"enabled": True, "strength": 0}, None, True),  # changes no pixel
        ({"enabled": False}, {"enabled": True, "approved": False}, True),
        (None, None, False),  # the render job still decides
        ({"enabled": True}, None, False),
        ({"enabled": False}, {"enabled": True, "approved": True}, False),
    ],
)
def test_untouched(
    colour: dict[str, object] | None, dust: dict[str, object] | None, want: bool
) -> None:
    photo = Photo(master_path="x", rotation=90, colour=colour, dust=dust)
    assert restore.untouched(photo) is False  # a scan photo never is
    photo.original = PhotoOriginal()
    assert restore.untouched(photo) is want
