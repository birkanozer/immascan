"""Disc photos inside the app (m36): the analysis job, and what happens to an original there."""

import hashlib
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import (
    analyse,
    cleanup,
    decode,
    disc_store,
    embeddings,
    faces,
    geo,
    imaging,
    jobs,
    lowmem,
    metadata,
    ocr,
    orientation_debug,
    restore,
)
from immascan_api.jobs import JobError, JobLost
from immascan_api.models import (
    Album,
    Disc,
    ExportHash,
    FaceSample,
    Job,
    KnownFile,
    OrientationLog,
    Person,
    Photo,
    PhotoFace,
    PhotoOriginal,
    Scan,
    Setting,
)
from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from test_faces import FACE, FIXTURE, needs_sface
from test_originals import assert_upright, claiming_profile, image, is_red, picture, tagged

DISC_JOBS = ("photo_render", "photo_faces", "photo_ocr", "photo_dust")


@pytest.fixture(autouse=True)
def hold_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "_claim", lambda *a: None)  # tests run handlers themselves


def engine_of(client: TestClient) -> Engine:
    return client.app.state.engine  # type: ignore[attr-defined, no-any-return]


def noise(seed: int) -> pyvips.Image:
    """A picture that looks like no other seed's."""
    a = np.random.default_rng(seed).integers(0, 256, (6, 8, 3), np.uint8)
    return image(a).resize(40, kernel="cubic").cast("uchar")


def faded(seed: int = 0) -> pyvips.Image:
    """A yellowed photo that the colour correction picks a preset for."""
    from test_restore import scene

    a = np.roll(scene(300, 450), 60 * seed, axis=1) * [0.78, 0.72, 0.52] + [0.14, 0.12, 0.06]
    return image((a * 255).astype(np.uint8)).resize(0.4)


def add_disc_photo(
    client: TestClient,
    data: Path,
    img: pyvips.Image,
    orientation: int = 1,
    suffix: str = ".jpg",
    file: dict[str, Any] | None = None,
    save: dict[str, Any] | None = None,
    **kw: Any,
) -> str:
    """What the import makes of a file: `img` as stored, with this EXIF orientation."""
    with Session(engine_of(client)) as s, s.begin():
        # colour left out: not decided, as in an album that corrects disc photos
        photo = Photo(index=0, rect={}, master_path="", **({"status": "review"} | kw))
        s.add(photo)
        s.flush()
        folder = data / "photos" / photo.id
        folder.mkdir(parents=True)
        master = folder / f"original-0123456789ab{suffix}"
        tagged(img, orientation).write_to_file(str(master), **(save or {}))
        w, h = decode.make_preview(master, folder / "preview.jpg")
        photo.master_path = str(master.relative_to(data))
        defaults: dict[str, Any] = {
            "path": "DCIM/IMG_1.JPG", "sha256": hashlib.sha256(master.read_bytes()).hexdigest(),
            "size": master.stat().st_size, "width": w, "height": h, "orientation": orientation,
            "format": {".jpg": "jpeg", ".png": "png", ".tif": "tiff"}[suffix],
        }  # fmt: skip
        photo.original = PhotoOriginal(**(defaults | (file or {})))
        return photo.id


def untouched_photo(client: TestClient, data: Path, img: pyvips.Image, *a: Any, **kw: Any) -> str:
    return add_disc_photo(client, data, img, *a, **({"colour": {"enabled": False}} | kw))


def row(client: TestClient, photo_id: str) -> Photo:
    with Session(engine_of(client)) as s:
        return s.get_one(Photo, photo_id)


def states(client: TestClient, ids: list[str]) -> list[int]:
    return [o.analysed for i in ids if (o := row(client, i).original)]


def kinds(client: TestClient, status: str | None = None) -> list[str]:
    with Session(engine_of(client)) as s:
        stmt = select(Job.kind).order_by(Job.id)
        return list(s.scalars(stmt.where(Job.status == status) if status else stmt))


def queue(client: TestClient) -> str:
    """The open job, claimed: (id)."""
    with Session(engine_of(client)) as s, s.begin():
        analyse.enqueue(s)
        job = s.scalars(select(Job).where(Job.kind == analyse.KIND, Job.status == "queued")).one()
        job.status, job.owner = "running", "api:1"  # type: ignore[assignment]
        return job.id


def run(client: TestClient) -> int:
    """Run the job to its end as the dispatcher does; how many slices it took."""
    job_id, slices = queue(client), 1
    while True:
        try:
            analyse.photo_analyse({"_job": [job_id, "api:1"]})
        except jobs.Again:
            slices += 1
            continue
        with Session(engine_of(client)) as s:
            assert s.get_one(Job, job_id).status == "done"
        return slices


def restart(client: TestClient) -> None:
    restore.queue_missing_renders(engine_of(client))


def run_kind(client: TestClient, kind: str, photo_id: str) -> None:
    """Run the queued job of the photo, which must be there."""
    with Session(engine_of(client)) as s, s.begin():
        job = s.scalars(
            select(Job).where(
                Job.kind == kind,
                Job.status == "queued",
                Job.payload["photo_id"].as_string() == photo_id,
            )
        ).one()
        job.status = "done"  # type: ignore[assignment]
    jobs.HANDLERS[kind]({"photo_id": photo_id})


# --- the job ------------------------------------------------------------------------------------


@pytest.mark.parametrize("corrected", [False, True])
def test_fifty_photos_make_no_job_each(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch, corrected: bool
) -> None:
    monkeypatch.setattr(faces, "detect", lambda _: [])  # faster
    ids = []
    for n in range(50):
        make = add_disc_photo if corrected else untouched_photo
        ids.append(make(app_client, data_dir, faded(n % 7)))
    restart(app_client)  # in the middle: nothing is analysed yet
    assert kinds(app_client) == [analyse.KIND]
    with Session(engine_of(app_client)) as s, s.begin():
        s.execute(update(Job).values(status="done"))
    run(app_client)
    assert states(app_client, ids) == [2] * 50
    restart(app_client)
    assert not set(kinds(app_client)) & set(DISC_JOBS)
    assert kinds(app_client, "queued") == []  # and nothing is analysed twice
    for i in ids:
        photo = row(app_client, i)
        assert photo.phash and (photo.render_path is not None) == corrected
        assert app_client.get(f"/api/photos/{i}").json()["rendered"]


def test_the_album_corrects_like_a_render_job(app_client: TestClient, data_dir: Path) -> None:
    a, b = (add_disc_photo(app_client, data_dir, faded()) for _ in range(2))
    run(app_client)
    first, second = row(app_client, a), row(app_client, b)
    assert first.colour and first.colour["enabled"] and first.colour["pick"]
    assert first.render_path and second.duplicate_of == a
    with Session(engine_of(app_client)) as s, s.begin():
        s.get_one(Photo, b).colour = first.colour
    restore.photo_render({"photo_id": b})
    again = row(app_client, b)
    assert again.render_path == second.render_path and again.phash == first.phash


class Killed(BaseException):
    pass


def die(client: TestClient) -> None:
    """The worker is killed in the job, and the dispatcher sees to that."""
    job_id = queue(client)
    with pytest.raises(Killed):
        analyse.photo_analyse({"_job": [job_id, "api:1"]})
    jobs._finish(engine_of(client), job_id, "api:1", "worker_crashed")


@pytest.mark.parametrize("kills", [1, 2])
def test_only_the_second_death_on_a_photo_leaves_it_out(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch, kills: int
) -> None:
    ids = [add_disc_photo(app_client, data_dir, faded(n)) for n in range(4)]
    real, left = analyse._analyse, [ids[1]] * kills

    def deadly(s: Session, data: Path, photo: Photo, others: restore.Others) -> bool:
        if photo.id in left:
            left.pop()
            raise Killed
        return real(s, data, photo, others)

    monkeypatch.setattr(analyse, "_analyse", deadly)
    die(app_client)
    assert states(app_client, ids) == [2, 1, 0, 0]
    assert kinds(app_client, "queued") == [analyse.KIND]
    if kills == 2:
        die(app_client)
        assert states(app_client, ids) == [2, 1 | analyse.STRUCK, 0, 0]
    run(app_client)
    assert states(app_client, ids) == [2, 3 if kills == 2 else 2, 2, 2]
    restart(app_client)
    assert kinds(app_client, "queued") == []
    # left out, it stays as it came, and Review does not wait for a render
    body = app_client.get(f"/api/photos/{ids[1]}").json()
    assert body["rendered"] and body["colour"]["enabled"] == (kills == 1)


def test_an_error_before_the_first_photo_blames_none(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [untouched_photo(app_client, data_dir, noise(n)) for n in range(2)]
    with monkeypatch.context() as m:
        m.setattr(restore, "Others", lambda _: 1 / 0)
        job_id = queue(app_client)
        with pytest.raises(ZeroDivisionError):
            analyse.photo_analyse({"_job": [job_id, "api:1"]})
    jobs._finish(engine_of(app_client), job_id, "api:1", "ZeroDivisionError")
    assert states(app_client, ids) == [0, 0] and kinds(app_client, "queued") == []


def test_a_photo_that_cannot_be_read_does_not_stop_the_others(
    app_client: TestClient, data_dir: Path
) -> None:
    ids = [add_disc_photo(app_client, data_dir, noise(n)) for n in range(4)]
    (data_dir / "photos" / ids[0] / "preview.jpg").unlink()
    (data_dir / row(app_client, ids[1]).master_path).write_bytes(b"\xff\xd8\xffno picture")
    (data_dir / "photos" / ids[2] / "preview.jpg").write_bytes(b"")
    run(app_client)
    assert states(app_client, ids) == [3, 3, 3, 2]


def test_a_full_disk_fails_the_job_not_the_photo(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [untouched_photo(app_client, data_dir, noise(n)) for n in range(2)]
    with monkeypatch.context() as m:
        m.setattr(disc_store, "free", lambda _: 0)
        m.setattr(faces, "detect", lambda _: (_ for _ in ()).throw(pyvips.Error("write error")))
        job_id = queue(app_client)
        with pytest.raises(pyvips.Error):
            analyse.photo_analyse({"_job": [job_id, "api:1"]})
    jobs._finish(engine_of(app_client), job_id, "api:1", "Error")
    assert states(app_client, ids) == [0, 0]
    assert kinds(app_client, "queued") == []  # a retry or the next start goes on, not a loop
    restart(app_client)
    assert kinds(app_client, "queued") == [analyse.KIND]


def test_slices_go_on_and_leave_no_mark(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [untouched_photo(app_client, data_dir, noise(n)) for n in range(3)]
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0)
    job_id = queue(app_client)
    for want in ([2, 0, 0], [2, 2, 0]):
        with pytest.raises(jobs.Again):
            analyse.photo_analyse({"_job": [job_id, "api:1"]})
        assert states(app_client, ids) == want
    analyse.photo_analyse({"_job": [job_id, "api:1"]})
    assert states(app_client, ids) == [2, 2, 2]


def test_photos_imported_at_the_very_end_are_not_forgotten(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = untouched_photo(app_client, data_dir, noise(1))
    late: list[str] = []
    real = jobs.complete

    def complete(s: Session, payload: dict[str, Any]) -> bool:
        if not late:  # an import commits right before the job ends, and finds it running
            late.append(untouched_photo(app_client, data_dir, noise(2)))
            with Session(engine_of(app_client)) as other, other.begin():
                analyse.enqueue(other)
        return real(s, payload)

    monkeypatch.setattr(jobs, "complete", complete)
    assert run(app_client) == 2
    assert states(app_client, [first, *late]) == [2, 2]
    assert kinds(app_client) == [analyse.KIND]


def test_only_the_oldest_job_works(app_client: TestClient, data_dir: Path) -> None:
    ids = [untouched_photo(app_client, data_dir, noise(n)) for n in range(2)]
    first = queue(app_client)
    with Session(engine_of(app_client)) as s, s.begin():
        s.get_one(PhotoOriginal, ids[0]).analysed = 1  # the first job is at it, on another worker
        second = Job(kind=analyse.KIND, payload={}, status="running", owner="api:2")
        s.add(second)
        s.flush()
        other = second.id
    analyse.photo_analyse({"_job": [other, "api:2"]})
    assert states(app_client, ids) == [1, 0]
    with Session(engine_of(app_client)) as s:
        assert [s.get_one(Job, i).status for i in (first, other)] == ["running", "done"]


def test_a_lost_job_keeps_nothing(app_client: TestClient, data_dir: Path) -> None:
    pid = untouched_photo(app_client, data_dir, noise(1))
    job_id = queue(app_client)
    with pytest.raises(JobLost):
        analyse.photo_analyse({"_job": [job_id, "worker:9"]})
    assert states(app_client, [pid]) == [0]


def test_a_photo_changed_or_deleted_meanwhile(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turned, gone, last = (untouched_photo(app_client, data_dir, noise(n)) for n in range(3))
    real, seen = faces.detect, []

    def detect(img: pyvips.Image) -> Any:
        seen.append((img.width, img.height))
        if len(seen) == 1:
            r = app_client.patch(f"/api/photos/{turned}", json={"rotation": 90})
            assert r.status_code == 200
        if len(seen) == 3:
            assert app_client.delete(f"/api/photos/{gone}").status_code == 204
        return real(img)

    monkeypatch.setattr(faces, "detect", detect)
    run(app_client)
    assert seen == [(320, 240), (240, 320), (320, 240), (320, 240)]
    assert states(app_client, [turned, last]) == [2, 2]
    assert not (data_dir / "photos" / gone).exists()


def test_progress_is_an_even_share(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(4):
        untouched_photo(app_client, data_dir, noise(n))
    seen: list[float] = []
    monkeypatch.setattr(jobs, "report", lambda _, f: seen.append(f))
    run(app_client)
    assert seen == pytest.approx([0.25, 0.5, 0.75, 1])


def test_low_memory_mode_keeps_one_group_of_models_at_a_time(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: list[str] = []

    def note(name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
        return lambda *a, **kw: (steps.append(name), fn(*a, **kw))[1]

    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
    monkeypatch.setattr(embeddings, "embed", note("vector", embeddings.embed))
    monkeypatch.setattr(imaging, "orientation_probs", note("side", imaging.orientation_probs))
    monkeypatch.setattr(faces, "detect", note("faces", faces.detect))
    monkeypatch.setattr(faces, "with_vectors", note("tags", faces.with_vectors))
    monkeypatch.setattr(lowmem, "release", note("release", lowmem.release))
    for n in range(2):
        untouched_photo(app_client, data_dir, noise(n))
    run(app_client)
    assert steps[1::2] == ["release"] * 8
    assert steps[::2] == ["vector", "side", "faces", "tags"] * 2


# --- duplicates ---------------------------------------------------------------------------------


def test_the_same_duplicates_as_find_duplicate(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hashes and vectors: near copies, turned ones, exported ones, pictures alone."""

    def embed(rgb: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:  # a coarse thumbnail as vector
        turns = []
        for k in range(4):
            v = np.rot90(rgb, -k)[::32, ::32].astype(np.float32).ravel()[:96] - 128
            v = np.pad(v, (0, 96 - len(v)))
            turns.append(v / np.linalg.norm(v))
        return np.stack(turns)

    monkeypatch.setattr(embeddings, "embed", embed)
    pictures = [noise(n % 5) for n in range(8)]
    pictures += [pictures[0].rot90(), (pictures[1] * 0.8).cast("uchar"), pictures[2].gaussblur(3)]
    exported = restore.turned_hashes(noise(3).thumbnail_image(256).numpy())[0]
    with Session(engine_of(app_client)) as s, s.begin():
        s.add(ExportHash(id="out", phash=exported[0], dhash=exported[1]))
        s.add(ExportHash(id="none", phash=exported[0], dhash=""))
    ids = [untouched_photo(app_client, data_dir, p) for p in pictures]
    run(app_client)
    found = []
    with Session(engine_of(app_client)) as s:
        for n, i in enumerate(ids):
            photo = s.get_one(Photo, i)
            got = (photo.duplicate_of, photo.duplicate_level, photo.duplicate_reason)
            # as a render of this photo right after the ones before it
            for later in ids[n:]:
                if later != i:
                    other = s.get_one(Photo, later)
                    other.phash = other.embedding_model = None
            s.flush()
            small = pyvips.Image.thumbnail(str(data_dir / "photos" / i / "preview.jpg"), 256)
            rgb = np.ascontiguousarray(small.numpy())
            assert got == restore.find_duplicate(s, photo, embed(rgb), restore.turned_hashes(rgb))
            s.rollback()
            found.append(got[0])
    assert found[5:8] == ids[:3] and found[3] == "out" and found[4] is None
    assert found[8] == ids[0]  # a turned copy


def test_a_duplicate_deleted_in_the_slice_is_not_named(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, c = (untouched_photo(app_client, data_dir, noise(1)) for _ in range(3))
    real, calls = faces.detect, []

    def detect(img: pyvips.Image) -> Any:
        calls.append(1)
        if len(calls) == 3:
            assert app_client.delete(f"/api/photos/{a}").status_code == 204
        return real(img)

    monkeypatch.setattr(faces, "detect", detect)
    run(app_client)
    assert row(app_client, b).duplicate_of is None  # cleared by the delete
    assert row(app_client, c).duplicate_of == b


# --- orientation --------------------------------------------------------------------------------


def test_sideways_photos_are_marked_never_turned(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sure = {"p": np.array([0.02, 0.95, 0.02, 0.01], np.float32)}
    asked: list[str | None] = []

    def probs(bgr: np.ndarray[Any, Any], model: str | None = None) -> np.ndarray[Any, Any]:
        asked.append(model)
        return sure["p"]

    monkeypatch.setattr(imaging, "orientation_probs", probs)
    with Session(engine_of(app_client)) as s, s.begin():
        s.add(Setting(key=orientation_debug.KEY, value=True))
    side = untouched_photo(app_client, data_dir, noise(1))
    by_exif = untouched_photo(app_client, data_dir, noise(2), 6)
    by_user = untouched_photo(app_client, data_dir, noise(3), rotation=90)
    run(app_client)
    sure["p"] = np.array([0.02, 0.02, 0.95, 0.01], np.float32)
    down = untouched_photo(app_client, data_dir, noise(4))
    run(app_client)
    sure["p"] = np.array([0.02, 0.8, 0.1, 0.08], np.float32)
    maybe = untouched_photo(app_client, data_dir, noise(5))
    run(app_client)
    assert set(asked) == {"v1"}
    unsure = {i: row(app_client, i).orientation_unsure for i in (side, by_exif, by_user)}
    assert unsure == {side: True, by_exif: False, by_user: False}
    assert not row(app_client, down).orientation_unsure
    assert not row(app_client, maybe).orientation_unsure
    assert row(app_client, side).rotation == 0
    with Session(engine_of(app_client)) as s:
        assert s.scalar(select(OrientationLog.id)) is None  # that log is for cuts
    listed = app_client.get("/api/photos?unsure=true").json()["items"]
    assert [p["id"] for p in listed] == [side]


@needs_sface
@pytest.mark.parametrize("orientation", [1, 6, 5])
def test_face_boxes_lie_on_the_face(
    app_client: TestClient, data_dir: Path, orientation: int
) -> None:
    upright = pyvips.Image.new_from_file(str(FIXTURE))
    # how a camera stores a picture that this orientation turns upright
    stored = {1: upright, 6: upright.rot270(), 5: upright.rot90().fliphor()}[orientation]
    pid = untouched_photo(app_client, data_dir, stored, orientation, save={"Q": 95})
    want = FACE

    def check() -> None:
        [face] = app_client.get(f"/api/photos/{pid}/faces").json()
        assert faces.box_iou(face["box"], want) > 0.7
        # and in the preview the browser shows, YuNet finds it there
        shown = pyvips.Image.new_from_buffer(app_client.get(f"/api/photos/{pid}/image").content, "")
        if app_client.get(f"/api/photos/{pid}").json()["rotation"] == 0:
            [(box, _)] = faces.detect(shown)
            assert faces.box_iou(face["box"], box) > 0.7
        assert (shown.width > shown.height) == (want is not FACE)

    run(app_client)
    check()
    assert app_client.patch(f"/api/photos/{pid}", json={"rotation": 90}).status_code == 200
    want = faces.rotate_box(FACE, 90)
    run_kind(app_client, "photo_render", pid)
    run_kind(app_client, "photo_faces", pid)
    check()
    body = {"box": faces.rotate_box({"x": 0.05, "y": 0.7, "w": 0.2, "h": 0.2}, 90)}
    r = app_client.post(f"/api/photos/{pid}/faces", json=body)
    assert r.status_code == 201, r.text
    master = data_dir / row(app_client, pid).master_path
    colours = {"colour": {"enabled": True, "preset": "faded"}, "rotation": 0}
    app_client.patch(f"/api/photos/{pid}", json=colours)
    run_kind(app_client, "photo_render", pid)
    render = pyvips.Image.new_from_file(str(data_dir / str(row(app_client, pid).render_path)))
    [(box, _)] = faces.detect(render)
    assert faces.box_iou(box, FACE) > 0.7
    assert (render.width, render.height) == (upright.width, upright.height)
    assert master.is_file()


@needs_sface
def test_faces_of_a_disc_photo_are_guessed_and_not_found_twice(
    app_client: TestClient, data_dir: Path
) -> None:
    img = pyvips.Image.new_from_file(str(FIXTURE))
    first = untouched_photo(app_client, data_dir, img)
    run(app_client)
    with Session(engine_of(app_client)) as s, s.begin():
        person = Person(name="Someone")
        s.add(person)
        s.flush()
        person_id = s.scalars(select(FaceSample)).one().person_id = person.id
        s.get_one(PhotoOriginal, first).analysed = 0
    second = untouched_photo(app_client, data_dir, img)
    run(app_client)
    with Session(engine_of(app_client)) as s:
        found = list(s.scalars(select(PhotoFace).order_by(PhotoFace.id)))
        assert [(f.photo_id, f.auto_person_id) for f in found] == [
            (first, None),
            (second, person_id),
        ]


FOUND = [
    ({"x": x, "y": 0.2, "w": 0.2, "h": 0.3}, np.full((112, 112, 3), 90, np.uint8))
    for x in (0.1, 0.6)
]


def boxes(client: TestClient, photo_id: str) -> list[float]:
    return [f["box"]["x"] for f in client.get(f"/api/photos/{photo_id}/faces").json()]


@pytest.mark.parametrize("killed", [False, True])
def test_a_second_look_never_looks_for_faces_again(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch, killed: bool
) -> None:
    monkeypatch.setattr(faces, "detect", lambda _: FOUND)
    moved, erased = (untouched_photo(app_client, data_dir, noise(n)) for n in range(2))
    run(app_client)
    assert boxes(app_client, erased) == [0.1, 0.6]
    app_client.delete("/api/faces-data")
    box = {"x": 0.3, "y": 0.6, "w": 0.2, "h": 0.3}  # where the user put it
    assert app_client.post(f"/api/photos/{moved}/faces", json={"box": box}).status_code == 201
    monkeypatch.setattr(embeddings, "available", lambda: True)  # vectors of a new model
    monkeypatch.setattr(embeddings, "embed", lambda _: np.eye(4, 8, dtype=np.float32))
    restart(app_client)
    assert states(app_client, [moved, erased]) == [analyse.SEARCHED] * 2
    if killed:
        real = analyse._analyse
        with monkeypatch.context() as m:
            m.setattr(analyse, "_analyse", lambda *a: (_ for _ in ()).throw(Killed()))
            die(app_client)
        assert states(app_client, [moved]) == [1 | analyse.SEARCHED]
        assert analyse._analyse is real
    with Session(engine_of(app_client)) as s, s.begin():
        s.get_one(Photo, erased).phash = None
    run(app_client)
    assert states(app_client, [moved, erased]) == [2, 2]
    assert row(app_client, erased).phash  # everything else was done again
    assert (boxes(app_client, moved), boxes(app_client, erased)) == ([0.3], [])


def free_to_write(data: Path) -> None:
    """Fails at once when anybody holds the write lock."""
    with sqlite3.connect(data / "immascan.db", timeout=0) as c:
        c.execute("BEGIN IMMEDIATE")
        c.rollback()
    c.close()


def test_nobody_waits_while_faces_are_embedded(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The vectors may come from another computer."""
    asked: list[int] = []

    def embed(db: Session, *_: Any) -> np.ndarray[Any, Any]:
        free_to_write(data_dir)
        asked.append(1)
        db.merge(Setting(key="threshold:x", value=len(asked)))  # as when a runner's pack changed
        db.flush()
        return np.ones(4, np.float32) / 2

    monkeypatch.setattr(faces, "embed", embed)
    monkeypatch.setattr(faces, "detect", lambda *_: FOUND)
    a, b = (untouched_photo(app_client, data_dir, noise(n)) for n in range(2))
    with Session(engine_of(app_client)) as s, s.begin():
        s.get_one(PhotoOriginal, b).analysed = 2
    run(app_client)
    assert states(app_client, [a]) == [2] and len(asked) == 2
    faces.photo_faces({"photo_id": b})
    assert boxes(app_client, a) == boxes(app_client, b) == [0.1, 0.6] and len(asked) == 4
    box = {"x": 0.3, "y": 0.6, "w": 0.2, "h": 0.3}
    face = app_client.post(f"/api/photos/{a}/faces", json={"box": box})
    assert face.status_code == 201
    url = f"/api/faces/{face.json()['id']}"
    assert app_client.patch(url, json={"box": box | {"x": 0.4}}).json()["box"]["x"] == 0.4
    assert len(asked) == 6
    faces.photo_faces({"photo_id": b})
    assert len(asked) == 6  # nothing new, nothing asked


@pytest.mark.parametrize("job", ["analyse", "faces"])
@pytest.mark.parametrize("change", ["turn", "delete"])
def test_a_photo_changed_while_its_faces_are_embedded(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch, job: str, change: str
) -> None:
    pid = untouched_photo(app_client, data_dir, noise(1))
    asked: list[int] = []

    def embed(*_: Any) -> np.ndarray[Any, Any]:
        asked.append(1)
        if len(asked) == 1 and change == "turn":
            app_client.patch(f"/api/photos/{pid}", json={"rotation": 90})
        elif len(asked) == 1:
            assert app_client.delete(f"/api/photos/{pid}").status_code == 204
        return np.ones(4, np.float32) / 2

    monkeypatch.setattr(faces, "embed", embed)
    monkeypatch.setattr(faces, "detect", lambda *_: FOUND)
    if job == "faces":
        faces.photo_faces({"photo_id": pid})
    else:
        run(app_client)
    if change == "delete":
        assert not (data_dir / "photos" / pid).exists()
        with Session(engine_of(app_client)) as s:
            assert s.scalar(select(FaceSample.id)) is None
    else:  # the boxes were those of the photo as it lay before
        assert boxes(app_client, pid) == ([0.1, 0.6] if job == "analyse" else [])
        assert len(asked) == (4 if job == "analyse" else 2)
        assert "photo_faces" in kinds(app_client, "queued")


# --- an original in the rest of the app ---------------------------------------------------------


@pytest.mark.parametrize("orientation", [6, 5])
@pytest.mark.parametrize("interlace", [False, True])
def test_a_turned_original_is_upright_everywhere(
    app_client: TestClient,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    orientation: int,
    interlace: bool,
) -> None:
    from test_originals import RED

    stored = image(picture(RED[orientation]))
    pid = untouched_photo(
        app_client, data_dir, stored, orientation, save={"interlace": interlace, "Q": 95}
    )
    url = f"/api/photos/{pid}"

    def shown(body: bytes) -> pyvips.Image:  # as a browser does: turned by its EXIF
        img = pyvips.Image.new_from_buffer(body, "").autorot()
        return pyvips.Image.new_from_buffer(img.pngsave_buffer(keep="none"), "")

    def got(variant: str) -> pyvips.Image:
        r = app_client.get(f"{url}/image?variant={variant}")
        assert r.status_code == 200, r.text
        return shown(r.content)

    assert_upright(got("preview"))
    assert_upright(got("original"))
    assert_upright(got("render"))
    body = {"enabled": True, "preset": "faded", "strength": 1}
    looked = app_client.post(f"{url}/colour/preview", json=body)
    assert_upright(shown(looked.content))
    app_client.patch(url, json={"colour": body})
    run_kind(app_client, "photo_render", pid)
    assert_upright(got("render"))
    assert_upright(got("preview"))
    render = pyvips.Image.new_from_file(str(data_dir / str(row(app_client, pid).render_path)))
    assert is_red(render, 4, 4) and render.get("orientation") == 1  # in its own pixels
    app_client.patch(url, json={"rotation": 90})
    for low in ("0", "1"):  # upright, before the photo's rotation: `process` turns both
        monkeypatch.setenv("IMMASCAN_LOW_MEMORY", low)
        restore.photo_dust({"photo_id": pid})
        mask = pyvips.Image.new_from_file(str(data_dir / "photos" / pid / "dustmask.png"))
        assert (mask.width, mask.height) == (300, 480)


def test_low_memory_corrects_the_same_from_files(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its large copies lie in files; dust is searched on the preview, which is small."""
    pid = untouched_photo(app_client, data_dir, noise(1))
    run(app_client)
    app_client.patch(f"/api/photos/{pid}", json={"colour": {"enabled": True, "clahe": True}})
    mask = data_dir / "photos" / pid / "dustmask.png"
    opened, looks = [], []
    real = imaging.open_master

    def open_master(path: Path, *args: Any, **kw: Any) -> pyvips.Image:
        opened.append(path.name.partition("-")[0])
        return real(path, *args, **kw)

    monkeypatch.setattr(imaging, "open_master", open_master)
    monkeypatch.setattr(restore, "IN_MEMORY", 0)
    for low in ("0", "1"):
        monkeypatch.setenv("IMMASCAN_LOW_MEMORY", low)
        restore.photo_dust({"photo_id": pid})
        spot = pyvips.Image.black(320, 240).draw_rect(255, 30, 30, 40, 9, fill=True)
        spot.pngsave(str(mask))
        with Session(engine_of(app_client)) as s:
            photo = s.get_one(Photo, pid)
            photo.dust = {"enabled": True, "approved": True, "mask": True, "method": "telea"}
            looks.append(restore.process(data_dir, photo).numpy())
    assert (looks[0] == looks[1]).all()
    assert opened == ["original", "original", "preview.jpg", "original"]


def test_colour_on_and_off_again(app_client: TestClient, data_dir: Path) -> None:
    pid = untouched_photo(app_client, data_dir, noise(1))
    run(app_client)
    before = row(app_client, pid)
    url = f"/api/photos/{pid}"
    assert not app_client.patch(url, json={"colour": {"enabled": True}}).json()["rendered"]
    run_kind(app_client, "photo_render", pid)
    assert app_client.get(url).json()["rendered"] and row(app_client, pid).render_path
    off = app_client.patch(url, json={"colour": {"enabled": False}}).json()
    assert off["rendered"]  # at once: nothing is waited for
    run_kind(app_client, "photo_render", pid)
    after = row(app_client, pid)
    assert after.render_path is None and app_client.get(url).json()["rendered"]
    assert (after.phash, after.dhash) == (before.phash, before.dhash)


def test_a_render_that_got_lost_comes_back_through_the_analysis(
    app_client: TestClient, data_dir: Path
) -> None:
    changed, old_look, failed = (untouched_photo(app_client, data_dir, noise(n)) for n in range(3))
    plain = untouched_photo(
        app_client, data_dir, noise(4), dust={"enabled": False, "approved": True},
        colour={"enabled": True, "strength": 0},
    )  # fmt: skip
    run(app_client)
    for pid in (changed, old_look, failed):
        app_client.patch(f"/api/photos/{pid}", json={"colour": {"enabled": True}})
        run_kind(app_client, "photo_render", pid)
    with Session(engine_of(app_client)) as s, s.begin():
        s.get_one(Photo, changed).render_path = None
        s.get_one(Photo, old_look).render_path = f"photos/{old_look}/versions/0123.jpg"
        s.get_one(Photo, failed).render_path = None
        s.add(Job(kind="photo_render", payload={"photo_id": failed}, status="failed"))
    restart(app_client)
    assert states(app_client, [changed, old_look, failed, plain]) == [4, 4, 2, 2]
    assert kinds(app_client, "queued") == [analyse.KIND]
    with Session(engine_of(app_client)) as s, s.begin():
        s.execute(update(Job).where(Job.status == "queued").values(status="done"))
    run(app_client)
    for pid in (changed, old_look):
        assert (data_dir / str(row(app_client, pid).render_path)).is_file()


def test_a_new_vector_model_means_one_analysis(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [untouched_photo(app_client, data_dir, noise(n)) for n in range(3)]
    run(app_client)
    with Session(engine_of(app_client)) as s, s.begin():
        s.get_one(PhotoOriginal, ids[1]).analysed = 3
        s.get_one(Photo, ids[2]).status = "exported"
    monkeypatch.setattr(embeddings, "available", lambda: True)
    restart(app_client)
    assert states(app_client, ids) == [4, 3, 2]
    assert kinds(app_client, "queued") == [analyse.KIND]


def test_global_settings_leave_a_disc_photo_alone(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "read", lambda *a: pytest.fail("no border to read"))
    app_client.put("/api/settings/auto_colour", json={"enabled": True, "preset": "faded"})
    app_client.put("/api/settings/auto_dust", json={"enabled": True})
    app_client.put("/api/settings/ocr", json={"enabled": True})
    r = app_client.post("/api/albums", json={"name": "A", "presets": {"disc_colour": True}})
    assert r.json()["presets"]["disc_colour"] is True
    with Session(engine_of(app_client)) as s:
        assert s.scalars(select(Album)).one().presets["disc_colour"]
    pid = untouched_photo(app_client, data_dir, noise(1))
    run(app_client)
    ocr.photo_ocr({"photo_id": pid})
    photo = row(app_client, pid)
    assert photo.colour == {"enabled": False} and photo.dust is None and photo.printed is None
    assert photo.render_path is None and not set(kinds(app_client)) & set(DISC_JOBS)


@pytest.mark.parametrize(
    ("suffix", "orientation", "whole"),
    [
        (".jpg", 1, True),
        (".jpg", 6, True),
        (".png", 1, True),
        (".png", 6, False),
        (".tif", 1, False),
    ],
)
def test_the_render_of_an_untouched_photo_is_its_file(
    app_client: TestClient, data_dir: Path, suffix: str, orientation: int, whole: bool
) -> None:
    pid = untouched_photo(app_client, data_dir, noise(1), orientation, suffix)
    folder = data_dir / "photos" / pid
    master = (folder / f"original-0123456789ab{suffix}").read_bytes()
    url = f"/api/photos/{pid}/image"
    r = app_client.get(f"{url}?variant=render")
    assert r.content == (master if whole else (folder / "preview.jpg").read_bytes())
    kind = {".jpg": "image/jpeg", ".png": "image/png"}[suffix] if whole else "image/jpeg"
    assert r.headers["content-type"] == kind
    assert not whole or r.headers["x-content-type-options"] == "nosniff"
    assert app_client.get(url).content == (folder / "preview.jpg").read_bytes()
    app_client.patch(f"/api/photos/{pid}", json={"rotation": 90})
    w, h = (240, 320) if orientation == 1 else (320, 240)
    for variant in ("render", "preview", "original"):
        r = app_client.get(f"{url}?variant={variant}")
        img = pyvips.Image.new_from_buffer(r.content, "")
        assert r.headers["content-type"] == "image/jpeg" and (img.width, img.height) == (w, h)


def test_requests_never_open_the_original(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = untouched_photo(app_client, data_dir, noise(1), save={"interlace": True})
    url = f"/api/photos/{pid}"

    real = imaging.open_image

    def refuse(path: Path, access: str = "sequential") -> pyvips.Image:
        if path.name.startswith("original-"):
            raise JobError("opened")
        return real(path, access)

    monkeypatch.setattr(imaging, "open_image", refuse)
    for path in ("", "/image", "/image?variant=original", "/colour/auto", "/colour/presets"):
        assert app_client.get(url + path).status_code == 200
    for path in ("/colour/lut", "/colour/preview"):
        assert app_client.post(url + path, json={"enabled": True}).status_code == 200
    box = {"x": 0.2, "y": 0.2, "w": 0.3, "h": 0.4}
    face = app_client.post(f"{url}/faces", json={"box": box})
    assert face.status_code == 201
    moved = app_client.patch(f"/api/faces/{face.json()['id']}", json={"box": box | {"x": 0.4}})
    assert moved.status_code == 200
    app_client.patch(url, json={"rotation": 90})
    assert app_client.get(f"{url}/image?variant=render").status_code == 200
    assert app_client.post(f"{url}/faces", json={"box": box}).status_code == 201
    app_client.patch(url, json={"colour": {"enabled": True}})
    assert app_client.get(f"{url}/image").status_code == 200
    assert app_client.get(f"{url}/image?variant=render").status_code == 409
    assert app_client.post(f"{url}/faces", json={"box": box}).status_code == 201


def test_low_memory_mode_reads_a_smaller_picture_for_the_faces(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    photo = row(app_client, untouched_photo(app_client, data_dir, noise(1)))
    sizes: list[int | None] = []
    real = imaging.open_master

    def note(path: Path, access: str = "sequential", long_side: int | None = None) -> pyvips.Image:
        sizes.append(long_side)
        return real(path, access, long_side)

    monkeypatch.setattr(imaging, "open_master", note)
    for lean in (False, True):
        monkeypatch.setattr(lowmem, "active", lambda lean=lean: lean)
        faces.oriented(data_dir, photo)
    assert sizes == [4096, 3000]


def test_retile_leaves_an_original_alone(app_client: TestClient, data_dir: Path) -> None:
    pid = untouched_photo(app_client, data_dir, noise(1), 1, ".tif")
    master = data_dir / row(app_client, pid).master_path
    before = master.read_bytes()
    restore.masters_retile({})
    assert master.read_bytes() == before
    assert {p.name for p in master.parent.iterdir()} == {master.name, "preview.jpg"}


# --- what its tags said, its end ----------------------------------------------------------------

CAMERA = {
    "taken_at": "2004-08-14T15:22:31", "file_date": "2004-08-20", "camera": "Canon PowerShot A70",
    "lat": 40.18, "lon": 29.06, "hint_open": True, "doubtful": True,
}  # fmt: skip


def scan_photo(client: TestClient) -> str:
    with Session(engine_of(client)) as s, s.begin():
        scan = Scan(source="import", path="scans/a.tif", width=10, height=10)
        s.add(scan)
        s.flush()
        photo = Photo(scan_id=scan.id, index=0, rect={}, master_path="m.tif", status="review")
        s.add(photo)
        s.flush()
        return photo.id


def add_disc(client: TestClient, disc_id: str) -> None:
    with Session(engine_of(client)) as s, s.begin():
        s.add(Disc(id=disc_id, identity=disc_id, media="cd", info={}, sector_bytes=2048, sectors=1))


def known(client: TestClient) -> dict[str, str]:
    with Session(engine_of(client)) as s:
        return {k.sha256: k.why for k in s.scalars(select(KnownFile))}


def test_the_original_in_the_api(app_client: TestClient, data_dir: Path) -> None:
    add_disc(app_client, "d1")
    file = CAMERA | {"disc_id": "d1", "damaged_bytes": 7}
    a = untouched_photo(app_client, data_dir, noise(1), file=file)
    b = untouched_photo(
        app_client, data_dir, noise(2), file={"path": "found/found_7.jpg", "carved": True}
    )
    scan = scan_photo(app_client)
    body = app_client.get(f"/api/photos/{a}").json()
    assert body["scan_id"] is None and body["original"] == {
        "name": "IMG_1.JPG", "disc_id": "d1", "format": "jpeg", "taken_at": "2004-08-14T15:22:31",
        "file_date": "2004-08-20", "camera": "Canon PowerShot A70", "lat": 40.18, "lon": 29.06,
        "doubtful": True, "hint": True, "damaged": True, "carved": False,
    }  # fmt: skip
    found = app_client.get(f"/api/photos/{b}").json()["original"]
    assert (found["name"], found["carved"], found["damaged"]) == ("found_7.jpg", True, False)
    assert app_client.get(f"/api/photos/{scan}").json()["original"] is None

    def ids(query: str) -> list[str]:
        return [p["id"] for p in app_client.get(f"/api/photos?{query}").json()["items"]]

    assert ids("") == [a, b, scan] and ids("disc=d1") == [a] and ids("disc=x") == []
    assert ids("disc=d1&unsure=true") == [] and ids("unsure=false") == [a, b, scan]


def test_apply_and_dismiss(app_client: TestClient, data_dir: Path) -> None:
    def add(**file: Any) -> str:
        return untouched_photo(app_client, data_dir, noise(1), file={"hint_open": True} | file)

    pid = add(**CAMERA)
    url = f"/api/photos/{pid}"
    for bad in (
        {"date": {"kind": "none"}},
        {"place": None},
        {"date_from_album": True},
        {"place_from_album": True},
    ):
        assert app_client.patch(url, json={"original": "apply"} | bad).status_code == 422
    assert app_client.patch(url, json={"original": "maybe"}).status_code == 422
    assert (
        app_client.post("/api/albums", json={"name": "A", "original": "apply"}).status_code == 422
    )
    body = app_client.patch(url, json={"original": "apply"}).json()
    day = {"kind": "exact", "from": "2004-08-14", "to": "2004-08-14", "text": None}
    assert body["date"] == day and not body["original"]["hint"]
    # no place data is installed: the position itself, to the last digit
    assert body["place"] == {
        "name": "40.18000, 29.06000", "lat": 40.18, "lon": 29.06, "place_id": None,
    }  # fmt: skip
    assert metadata.keeps_date(row(app_client, pid)) and metadata.keeps_place(row(app_client, pid))

    filed = add(file_date="2003-05-01")
    dismissed = add(**CAMERA)
    nothing = add()
    scan = scan_photo(app_client)
    r = app_client.patch("/api/photos", json={"ids": [filed, nothing, scan], "original": "apply"})
    assert r.status_code == 200
    got = {p["id"]: p for p in r.json()}
    assert got[filed]["date"]["from"] == "2003-05-01" and got[filed]["place"] is None
    assert got[nothing]["date"]["kind"] == got[scan]["date"]["kind"] == "none"
    assert not got[nothing]["original"]["hint"]
    r = app_client.patch("/api/photos", json={"ids": [dismissed, scan], "original": "dismiss"})
    assert r.status_code == 200 and not r.json()[0]["original"]["hint"]
    assert r.json()[0]["date"]["kind"] == "none" and r.json()[0]["place"] is None


def test_an_applied_date_beats_the_albums_and_the_place_gets_a_name(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    year = {"kind": "year", "from": "1999-01-01", "to": "1999-12-31"}
    there = {"name": "Izmir", "lat": 38.4, "lon": 27.1}
    album = app_client.post("/api/albums", json={"name": "A", "date": year, "place": there}).json()
    pid = untouched_photo(app_client, data_dir, noise(1), file=CAMERA)
    app_client.post(f"/api/albums/{album['id']}/photos", json={"ids": [pid]})
    assert app_client.get(f"/api/photos/{pid}").json()["date_from_album"]
    near = geo.Candidate(name="Bursa, Türkiye", lat=40.2, lon=29.1, source="geonames")
    monkeypatch.setattr(geo, "nearest_local", lambda *a: near)
    body = app_client.patch(f"/api/photos/{pid}", json={"original": "apply"}).json()
    assert body["date"]["from"] == "2004-08-14" and not body["date_from_album"]
    assert body["place"]["name"] == "Bursa, Türkiye" and body["place"]["lat"] == 40.18
    assert not body["place_from_album"]


def test_a_deleted_file_is_known(app_client: TestClient, data_dir: Path) -> None:
    ids = [
        untouched_photo(app_client, data_dir, noise(1), file={"sha256": sha})
        for sha in ("a", "b", "b", "c")
    ]
    with Session(engine_of(app_client)) as s, s.begin():
        s.add(KnownFile(sha256="c", why="exported"))
        s.add(Job(kind="photo_faces", payload={"photo_id": ids[0]}, status="running"))
    assert app_client.post("/api/photos/delete", json={"ids": ids}).status_code == 409
    assert known(app_client) == {"c": "exported"}
    with Session(engine_of(app_client)) as s, s.begin():
        s.execute(update(Job).values(status="done"))
    r = app_client.post("/api/photos/delete", json={"ids": [*ids, scan_photo(app_client)]})
    assert r.status_code == 204
    assert known(app_client) == {"a": "deleted", "b": "deleted", "c": "exported"}
    assert not list((data_dir / "photos").iterdir())
    with Session(engine_of(app_client)) as s:
        assert s.scalar(select(PhotoOriginal.photo_id)) is None


def test_cleanup_of_an_exported_disc_photo(app_client: TestClient, data_dir: Path) -> None:
    done = [
        untouched_photo(app_client, data_dir, noise(n), status="exported", file={"sha256": str(n)})
        for n in range(2)
    ]
    state = app_client.get("/api/cleanup").json()  # every disc photo is exported: still no scan
    assert (state["exported"], state["scans"]) == (2, 0)
    kept = untouched_photo(app_client, data_dir, noise(3))
    with Session(engine_of(app_client)) as s, s.begin():
        s.add(KnownFile(sha256="0", why="exported"))
    cleanup.run_cleanup({"mode": "exported"})
    assert [p.name for p in (data_dir / "photos").iterdir()] == [kept]
    assert known(app_client) == {"0": "exported"}  # the export writes it, not the cleanup
    for i in done:
        assert app_client.get(f"/api/photos/{i}").status_code == 404


def test_daily_pruning_does_not_write_for_untouched_photos(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    untouched_photo(app_client, data_dir, noise(1), status="ready")
    changed = untouched_photo(app_client, data_dir, noise(2), status="ready")
    folder = restore.versions_dir(data_dir, changed)
    folder.mkdir()
    (folder / "old.jpg").write_bytes(b"x")
    seen: list[str] = []
    real = restore.prune
    monkeypatch.setattr(restore, "prune", lambda s, d, i, k: (seen.append(i), real(s, d, i, k)))
    later = datetime.now(UTC) + timedelta(days=10)
    restore.prune_versions(data_dir, 5, later)
    assert seen == [changed] and not list(folder.iterdir())


def test_an_export_before_the_analysis_hashes_the_preview(
    app_client: TestClient, data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not the file itself: a decoder outside `open_master` believes all that a stranger's file
    says, here 234 MB for a profile of 500 bytes."""
    import test_export

    monkeypatch.setenv("IMMASCAN_EXPORT_ROOT", str(tmp_path / "root"))
    (tmp_path / "root").mkdir()
    ink = (255 - noise(1)).cast("uchar").bandjoin(0).copy(interpretation="cmyk").copy()
    ink.set_type(pyvips.GValue.blob_type, "icc-profile-data", claiming_profile(80, 4))
    pid = untouched_photo(app_client, data_dir, ink, 6, status="ready", rotation=90)
    test_export.run(app_client, data_dir, [pid], test_export.folder_target(app_client))
    photo = row(app_client, pid)
    assert photo.status == "exported"
    look = restore.make_look(data_dir, photo)
    assert (photo.phash, photo.dhash) == look.hash_turns[0]
