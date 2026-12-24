import shutil
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime
import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import cleanup, faces, imaging, jobs
from immascan_api.models import FaceEmbedding, FaceSample, Job, Person, Photo, PhotoFace, Scan
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

needs_sface = pytest.mark.skipif(
    faces.sface_path() is None, reason="SFace weights missing: run scripts/dev_models.sh"
)
FIXTURE = Path(__file__).parent / "fixtures" / "faces" / "armstrong.jpg"
# where the fixture's one face is, normalised (found by YuNet, checked by eye)
FACE = {"x": 0.534, "y": 0.193, "w": 0.159, "h": 0.166}


@pytest.fixture(autouse=True)
def hold_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "_claim", lambda *a: None)  # tests run handlers themselves


def engine_of(client: TestClient) -> Engine:
    return client.app.state.engine  # type: ignore[attr-defined, no-any-return]


def add_photo(client: TestClient, data: Path, rotation: int = 0, bits: int = 8) -> str:
    with Session(engine_of(client)) as s, s.begin():
        scan = Scan(source="import", path="", width=960, height=1200)
        s.add(scan)
        s.flush()
        photo = Photo(scan_id=scan.id, index=0, rect={}, master_path="", rotation=rotation)
        s.add(photo)
        s.flush()
        folder = data / "photos" / photo.id
        folder.mkdir(parents=True)
        photo.master_path = f"photos/{photo.id}/master.tif"
        img = pyvips.Image.new_from_file(str(FIXTURE))
        (img * 257 if bits == 16 else img).cast("ushort" if bits == 16 else "uchar").tiffsave(
            str(data / photo.master_path)
        )
        return photo.id


def rows(client: TestClient, model: type[Any], *where: Any) -> list[Any]:
    with Session(engine_of(client)) as s:
        return list(s.scalars(select(model).where(*where)))


# --- geometry ---------------------------------------------------------------------------------


@pytest.mark.parametrize("degrees", [90, 180, 270])
def test_rotate_box_follows_the_pixels(degrees: int) -> None:
    img = np.zeros((40, 80), np.uint8)  # 80 wide, 40 high
    img[8:20, 50:70] = 255
    box = {"x": 50 / 80, "y": 8 / 40, "w": 20 / 80, "h": 12 / 40}
    turned = pyvips.Image.new_from_array(img).rot(f"d{degrees}").numpy()
    h, w = turned.shape
    ys, xs = np.nonzero(turned)
    expect = {"x": xs.min() / w, "y": ys.min() / h, "w": (xs.max() + 1 - xs.min()) / w}
    expect["h"] = (ys.max() + 1 - ys.min()) / h
    got = faces.rotate_box(box, degrees)
    assert got == pytest.approx(expect)


def test_box_iou() -> None:
    a = {"x": 0.0, "y": 0.0, "w": 0.5, "h": 0.5}
    assert faces.box_iou(a, a) == 1
    assert faces.box_iou(a, {"x": 0.5, "y": 0.5, "w": 0.5, "h": 0.5}) == 0
    assert faces.box_iou(a, {"x": 0.25, "y": 0.0, "w": 0.5, "h": 0.5}) == pytest.approx(1 / 3)


# --- real models (YuNet and SFace ship in the repo) -----------------------------------------


@needs_sface
def test_detect_finds_the_face_and_the_embedding_is_stable() -> None:
    img = pyvips.Image.new_from_file(str(FIXTURE))
    [(box, crop)] = faces.detect(img)
    assert faces.box_iou(box, FACE) > 0.8
    assert crop.shape == (112, 112, 3)
    vec = faces.embed(None, faces.SFACE_ID, crop)  # type: ignore[arg-type]
    assert (
        vec.dtype == np.float32 and vec.shape == (128,) and np.linalg.norm(vec) == pytest.approx(1)
    )
    mirrored = faces.embed(None, faces.SFACE_ID, crop[:, ::-1].copy())  # type: ignore[arg-type]
    assert float(vec @ mirrored) > 0.363  # SFace's same-person cosine threshold
    manual = faces.embed(None, faces.SFACE_ID, faces.manual_crop(img, FACE))  # type: ignore[arg-type]
    assert float(vec @ manual) > 0.8  # a hand-drawn box lands on the same face


def test_low_memory_mode_finds_the_same_faces(monkeypatch: pytest.MonkeyPatch) -> None:
    """There YuNet runs in ONNX Runtime, and its answers are decoded here, not by OpenCV."""
    face = pyvips.Image.new_from_file(str(FIXTURE))
    group = pyvips.Image.black(1099, 850, bands=3).copy(interpretation="srgb")
    for x, y, scale in ((10, 20, 0.7), (500, 60, 0.3), (505, 480, 0.25), (800, 90, 0.33)):
        group = group.insert(face.resize(scale), x, y)
    counts = []
    for img in (face, group, group.rot90(), group.crop(0, 0, 33, 31), group.resize(0.3)):
        bgr = np.ascontiguousarray(img.numpy()[..., ::-1])
        monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "0")
        usual = imaging.yunet_rows(bgr)
        monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
        lean = imaging.yunet_rows(bgr)
        assert lean.dtype == usual.dtype and lean.shape == usual.shape
        np.testing.assert_allclose(lean, usual, atol=0.01)
        counts.append(len(usual))
    assert counts[0] == 1 and counts[1] >= 3 and counts[3] == 0


@needs_sface
def test_low_memory_mode_embeds_the_same_vector(monkeypatch: pytest.MonkeyPatch) -> None:
    """It runs SFace in ONNX Runtime; samples from both modes are compared with each other."""
    [(_, crop)] = faces.detect(pyvips.Image.new_from_file(str(FIXTURE)))
    faces._load_sface.cache_clear()
    usual = faces.embed(None, faces.SFACE_ID, crop)  # type: ignore[arg-type]
    faces._load_sface.cache_clear()
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
    lean = faces.embed(None, faces.SFACE_ID, crop)  # type: ignore[arg-type]
    faces._load_sface.cache_clear()
    np.testing.assert_allclose(lean, usual, atol=1e-5)


@needs_sface
def test_low_memory_mode_maps_the_split_weights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The image build splits SFace; the vector is that of the whole file."""
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
    path = tmp_path / faces.SFACE_FILE
    shutil.copy(faces.sface_path() or "", path)
    crop = np.random.default_rng(1).integers(0, 256, (112, 112, 3), np.uint8)
    faces._load_sface.cache_clear()
    whole = faces._load_sface(path)(crop)
    faces.split_sface(path)
    assert path.with_suffix(".split.onnx").stat().st_size < 1 << 20  # the graph alone
    opened: list[str] = []
    create = onnxruntime.InferenceSession
    monkeypatch.setattr(
        onnxruntime,
        "InferenceSession",
        lambda p, *a, **kw: (opened.append(p), create(p, *a, **kw))[1],
    )
    faces._load_sface.cache_clear()
    split = faces._load_sface(path)(crop)
    faces._load_sface.cache_clear()
    assert opened == [str(path.with_suffix(".split.onnx"))]
    np.testing.assert_array_equal(split, whole)


@needs_sface
def test_manual_box_without_a_face_is_resized() -> None:
    img = pyvips.Image.new_from_file(str(FIXTURE))
    assert faces.manual_crop(img, {"x": 0.02, "y": 0.8, "w": 0.2, "h": 0.1}).shape == (112, 112, 3)


@needs_sface
def test_sixteen_bit_masters_are_cut_as_eight_bit(app_client: TestClient, data_dir: Path) -> None:
    photo_id = add_photo(app_client, data_dir, bits=16)
    with Session(engine_of(app_client)) as s:
        img = faces.oriented(data_dir, s.get_one(Photo, photo_id))
    assert img.format == "uchar" and img.bands == 3
    assert len(faces.detect(img)) == 1


# --- job and API --------------------------------------------------------------------------------


def fake_rows(_: Any) -> np.ndarray[Any, Any]:
    """One 'face' in the middle of whatever it is shown, with landmarks inside the box."""
    return np.array(
        [[300, 300, 200, 200, 350, 380, 450, 380, 400, 420, 360, 460, 440, 460, 0.9]], np.float32
    )


@needs_sface
def test_detection_is_idempotent_and_keeps_user_boxes(
    app_client: TestClient, data_dir: Path
) -> None:
    photo_id = add_photo(app_client, data_dir)
    with Session(engine_of(app_client)) as s:
        photo = s.get_one(Photo, photo_id)
        assert faces.detect_photo(s, data_dir, photo, fake_rows) == 1
        assert faces.detect_photo(s, data_dir, photo, fake_rows) == 0  # a crashed job runs again
        [face] = s.scalars(select(PhotoFace)).all()
        assert not face.confirmed
        sample = s.get_one(FaceSample, face.sample_id)
        assert (data_dir / sample.crop_path).is_file()
        [emb] = s.scalars(select(FaceEmbedding)).all()
        assert emb.model_id == faces.SFACE_ID and len(emb.vector) == 128 * 4


@needs_sface
def test_job_handler_detects(app_client: TestClient, data_dir: Path) -> None:
    photo_id = add_photo(app_client, data_dir)
    faces.photo_faces({"photo_id": photo_id})
    assert len(rows(app_client, PhotoFace)) == 1  # YuNet finds the fixture's face
    faces.photo_faces({"photo_id": "nope"})  # deleted meanwhile: nothing to do


@needs_sface
def test_manual_face_lifecycle(app_client: TestClient, data_dir: Path) -> None:
    photo_id = add_photo(app_client, data_dir)
    url = f"/api/photos/{photo_id}/faces"
    assert app_client.get(url).json() == []
    bad = {"x": 0.9, "y": 0.1, "w": 0.3, "h": 0.2}
    assert app_client.post(url, json={"box": bad}).status_code == 422
    assert app_client.post(url, json={"box": {**FACE, "w": 0.001}}).status_code == 422
    res = app_client.post(url, json={"box": FACE})
    assert res.status_code == 201
    face = res.json()
    assert face["confirmed"] and face["person_id"] is None and face["stage"] == "unknown"
    assert app_client.get(url).json() == [face]
    crop = data_dir / "faces" / f"{face['sample_id']}.png"
    assert crop.is_file()
    [before] = rows(app_client, FaceEmbedding)

    moved = {**FACE, "x": FACE["x"] + 0.02}
    res = app_client.patch(f"/api/faces/{face['id']}", json={"box": moved})
    assert res.json()["box"] == pytest.approx(moved)
    [after] = rows(app_client, FaceEmbedding)
    assert after.vector != before.vector  # re-cropped and re-embedded
    assert app_client.patch(f"/api/faces/{face['id']}", json={"box": bad}).status_code == 422

    assert app_client.delete(f"/api/faces/{face['id']}").status_code == 204
    assert not crop.exists()
    assert not rows(app_client, FaceSample) and not rows(app_client, FaceEmbedding)
    assert app_client.delete(f"/api/faces/{face['id']}").json()["detail"] == "face_not_found"
    assert app_client.get("/api/photos/nope/faces").json()["detail"] == "photo_not_found"


@needs_sface
def test_a_deleted_box_does_not_come_back_and_follows_rotation(
    app_client: TestClient, data_dir: Path
) -> None:
    photo_id = add_photo(app_client, data_dir)
    with Session(engine_of(app_client)) as s:
        photo = s.get_one(Photo, photo_id)
        assert faces.detect_photo(s, data_dir, photo, fake_rows) == 1
        face_id, box = s.scalars(select(PhotoFace.id)).one(), s.scalars(select(PhotoFace.box)).one()
    assert app_client.delete(f"/api/faces/{face_id}").status_code == 204
    with Session(engine_of(app_client)) as s:
        photo = s.get_one(Photo, photo_id)
        assert faces.detect_photo(s, data_dir, photo, fake_rows) == 0  # same box: rejected
    # the same box deleted again does not pile up a second entry
    again = app_client.post(f"/api/photos/{photo_id}/faces", json={"box": box}).json()
    assert app_client.delete(f"/api/faces/{again['id']}").status_code == 204
    assert len(rows(app_client, Photo, Photo.id == photo_id)[0].rejected_boxes) == 1
    assert app_client.patch(f"/api/photos/{photo_id}", json={"rotation": 90}).status_code == 200
    with Session(engine_of(app_client)) as s:
        assert s.get_one(Photo, photo_id).rejected_boxes == [
            pytest.approx(faces.rotate_box(box, 90))
        ]


@needs_sface
def test_deleting_a_box_keeps_a_named_sample(app_client: TestClient, data_dir: Path) -> None:
    photo_id = add_photo(app_client, data_dir)
    face = app_client.post(f"/api/photos/{photo_id}/faces", json={"box": FACE}).json()
    with Session(engine_of(app_client)) as s, s.begin():
        person = Person(name="Someone")
        s.add(person)
        s.flush()
        s.get_one(FaceSample, face["sample_id"]).person_id = person.id
    assert app_client.delete(f"/api/faces/{face['id']}").status_code == 204
    assert not rows(app_client, PhotoFace)
    assert len(rows(app_client, FaceSample)) == 1
    assert (data_dir / "faces" / f"{face['sample_id']}.png").is_file()


@needs_sface
def test_a_down_embedder_keeps_the_box_without_a_vector(
    app_client: TestClient, data_dir: Path
) -> None:
    from immascan_api.models import Setting

    photo_id = add_photo(app_client, data_dir)
    with Session(engine_of(app_client)) as s, s.begin():
        s.add(Setting(key="embedder", value="offline-model"))
    assert app_client.post(f"/api/photos/{photo_id}/faces", json={"box": FACE}).status_code == 201
    assert len(rows(app_client, FaceSample)) == 1 and not rows(app_client, FaceEmbedding)


@needs_sface
def test_rotating_the_photo_turns_its_boxes_and_searches_again(
    app_client: TestClient, data_dir: Path
) -> None:
    photo_id = add_photo(app_client, data_dir)
    face = app_client.post(f"/api/photos/{photo_id}/faces", json={"box": FACE}).json()
    for _ in range(2):  # twice: one waiting detection job, not two
        app_client.patch(f"/api/photos/{photo_id}", json={"rotation": 90})
        app_client.patch(f"/api/photos/{photo_id}", json={"rotation": 0})
        app_client.patch(f"/api/photos/{photo_id}", json={"rotation": 90})
    [got] = app_client.get(f"/api/photos/{photo_id}/faces").json()
    assert got["id"] == face["id"]
    assert got["box"] == pytest.approx(faces.rotate_box(FACE, 90))
    assert len(rows(app_client, Job, Job.kind == "photo_faces")) == 1


@needs_sface
def test_redetect_endpoint_queues_one_job(app_client: TestClient, data_dir: Path) -> None:
    photo_id = add_photo(app_client, data_dir)
    url = f"/api/photos/{photo_id}/faces/detect"
    first, second = app_client.post(url), app_client.post(url)
    assert first.status_code == 202 and first.json()["id"] == second.json()["id"]
    assert first.json()["payload"] == {"photo_id": photo_id}  # an id, never a name or a vector
    assert app_client.post("/api/photos/nope/faces/detect").status_code == 404


@needs_sface
def test_clearing_a_photo_drops_unnamed_samples_only(
    app_client: TestClient, data_dir: Path
) -> None:
    photo_id = add_photo(app_client, data_dir)
    url = f"/api/photos/{photo_id}/faces"
    named = app_client.post(url, json={"box": FACE}).json()
    other = app_client.post(url, json={"box": {**FACE, "x": 0.1}}).json()
    with Session(engine_of(app_client)) as s, s.begin():
        person = Person(name="Someone")
        s.add(person)
        s.flush()
        s.get_one(FaceSample, named["sample_id"]).person_id = person.id
        s.get_one(Photo, photo_id).status = "exported"
    with Session(engine_of(app_client)) as s:
        assert cleanup.clear_photos(s, data_dir, [photo_id]) == 1
    [kept] = rows(app_client, FaceSample)
    assert kept.id == named["sample_id"] and kept.source_photo_id is None
    assert (data_dir / kept.crop_path).is_file()
    assert not (data_dir / "faces" / f"{other['sample_id']}.png").exists()


def test_rotate_box_never_leaves_the_photo() -> None:
    """A box cut off at the bottom edge by float rounding (y + h a hair over 1) must still turn
    into a box the API accepts."""
    edge = {"x": 0.1, "y": 0.9071475863456726, "w": 0.2, "h": 0.09285243600606919}
    for degrees in (90, 180, 270):
        got = faces.rotate_box(edge, degrees)
        assert faces.Box(**got)


@needs_sface
def test_faces_of_a_rotated_edge_box_still_list(app_client: TestClient, data_dir: Path) -> None:
    photo_id = add_photo(app_client, data_dir)
    box = {"x": 0.3, "y": 0.9071475863456726, "w": 0.2, "h": 0.09285243600606918}
    assert app_client.post(f"/api/photos/{photo_id}/faces", json={"box": box}).status_code == 201
    assert app_client.patch(f"/api/photos/{photo_id}", json={"rotation": 90}).status_code == 200
    assert app_client.get(f"/api/photos/{photo_id}/faces").status_code == 200


@needs_sface
def test_manual_crop_of_a_big_master_matches_the_small_one() -> None:
    small = pyvips.Image.new_from_file(str(FIXTURE))
    big = small.resize(4)  # 3840 x 4800: the YuNet input is shrunk, the crop still comes from here
    a = faces.embed(None, faces.SFACE_ID, faces.manual_crop(small, FACE))  # type: ignore[arg-type]
    b = faces.embed(None, faces.SFACE_ID, faces.manual_crop(big, FACE))  # type: ignore[arg-type]
    assert float(a @ b) > 0.9


@needs_sface
def test_degenerate_landmarks_fall_back_to_the_squared_box(monkeypatch: pytest.MonkeyPatch) -> None:
    import cv2

    monkeypatch.setattr(cv2, "estimateAffinePartial2D", lambda *a, **k: (None, None))
    [(_, crop)] = faces.detect(pyvips.Image.new_from_file(str(FIXTURE)))
    assert crop.shape == (112, 112, 3)


@needs_sface
def test_tampered_weights_cost_the_vector_not_the_box(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    faces._load_sface.cache_clear()
    monkeypatch.setattr(faces, "SFACE_SHA256", "0" * 64)
    try:
        photo_id = add_photo(app_client, data_dir)
        res = app_client.post(f"/api/photos/{photo_id}/faces", json={"box": FACE})
        assert res.status_code == 201 and not rows(app_client, FaceEmbedding)
    finally:
        faces._load_sface.cache_clear()


@needs_sface
def test_a_recut_photo_keeps_its_named_face(app_client: TestClient, data_dir: Path) -> None:
    """The re-crop drops the box; the next detection hands the same named sample the new box."""
    photo_id = add_photo(app_client, data_dir)
    face = app_client.post(f"/api/photos/{photo_id}/faces", json={"box": FACE}).json()
    pid = app_client.post("/api/people", json={"name": "Someone"}).json()["id"]
    app_client.patch(f"/api/faces/{face['id']}", json={"person_id": pid})
    with Session(engine_of(app_client)) as s:
        faces.drop_boxes(s, photo_id)  # what apply_rects does for a re-cut photo
        s.commit()
        assert not s.scalars(select(PhotoFace)).all()
        faces.detect_photo(s, data_dir, s.get_one(Photo, photo_id))
    [kept] = rows(app_client, FaceSample)
    assert kept.id == face["sample_id"] and kept.person_id == pid
    [box] = rows(app_client, PhotoFace)
    assert box.sample_id == kept.id and box.confirmed
