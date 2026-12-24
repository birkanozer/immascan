"""Looking through a video (m37): poster, strip and faces, in slices that survive a crash."""

import hashlib
import itertools
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import (
    disc_store,
    faces,
    imaging,
    jobs,
    lowmem,
    video_faces,
    video_scan,
    video_tools,
)
from immascan_api.models import (
    FaceEmbedding,
    FaceSample,
    Job,
    Person,
    Photo,
    PhotoFace,
    PhotoOriginal,
    Video,
)
from sqlalchemy import select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from test_faces import needs_sface
from test_video_tools import slide_show, wrong_bytes

Clip = Callable[[str], Path]
claim = jobs._claim


class Killed(BaseException):
    """What the handler cannot catch: its process is gone."""


@pytest.fixture(autouse=True)
def hold_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "_claim", lambda *a: None)  # tests run handlers themselves


def engine_of(client: TestClient) -> Engine:
    return client.app.state.engine  # type: ignore[attr-defined, no-any-return]


def add(client: TestClient, data: Path, src: Path, faces: bool = True) -> str:
    """What the import makes of a video file."""
    with src.open("rb") as f:
        name = video_tools.demuxer(f.read(video_tools.HEAD), src.suffix)
    assert name
    p = video_tools.probe(src, name)
    with Session(engine_of(client)) as s, s.begin():
        photo = Photo(index=0, rect={}, master_path="", status="review", media="video")
        s.add(photo)
        s.flush()
        folder = data / "photos" / photo.id
        folder.mkdir(parents=True)
        source = folder / f"source{src.suffix}"
        source.write_bytes(src.read_bytes())
        pyvips.Image.black(64, 48, bands=3).jpegsave(str(folder / "preview.jpg"))
        photo.master_path = f"photos/{photo.id}/preview.jpg"
        photo.original = PhotoOriginal(
            path="MOVIE.AVI", sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            size=source.stat().st_size, format=src.suffix[1:], width=p.width, height=p.height,
            source_path=f"photos/{photo.id}/{source.name}", analysed=2,
        )  # fmt: skip
        photo.video = Video(
            container=name, video_codec=p.codec, audio_codecs=[a.codec for a in p.audio],
            width=p.width, height=p.height, interlaced=p.interlaced, subtitles=False,
            export_as=video_tools.plan(p).export_as, scan_faces=faces,
        )  # fmt: skip
        return photo.id


def video(client: TestClient, photo_id: str) -> Video:
    with Session(engine_of(client)) as s:
        return s.get_one(Video, photo_id)


def scan(client: TestClient, die: type[BaseException] | None = None) -> int:
    """Run the job as the dispatcher does until none is open; how many slices it took."""
    engine, slices = engine_of(client), 0
    with Session(engine) as s, s.begin():
        video_scan.enqueue(s)
    while True:
        with Session(engine) as s, s.begin():
            job = s.scalar(select(Job).where(Job.kind == "video_scan", Job.status == "queued"))
            if job is None:
                return slices
            job.status, job.owner = "running", "api:1"  # type: ignore[assignment]
            job_id = job.id
        slices, error = slices + 1, None
        try:
            video_scan.video_scan({"_job": [job_id, "api:1"]})
        except jobs.Again:
            jobs._again(engine, job_id, "api:1")
            continue
        except jobs.JobError as e:
            error = str(e)
        except Killed:
            error = "worker_crashed"
        jobs._finish(engine, job_id, "api:1", error)
        if error and error != "worker_crashed":
            raise jobs.JobError(error)


Row = tuple[int | None, int | None, dict[str, float]]


def rows(client: TestClient, photo_id: str) -> list[Row]:
    with Session(engine_of(client)) as s:
        found = s.scalars(select(PhotoFace).where(PhotoFace.photo_id == photo_id))
        return sorted(((f.at_ms, f.seconds, f.box) for f in found), key=lambda r: (r[0], r[2]["x"]))


def work(data: Path) -> list[Path]:
    return list((data / "work").glob("*"))


def picture(data: Path, photo_id: str, name: str) -> pyvips.Image:
    return pyvips.Image.new_from_file(str(data / "photos" / photo_id / name))


def looks_like(a: pyvips.Image, b: pyvips.Image) -> bool:
    x, y = (i.thumbnail_image(32, height=24, size="force").numpy().astype(int) for i in (a, b))
    return bool(np.abs(x - y).mean() < 12)


@needs_sface
def test_two_people_become_two_faces(app_client: TestClient, data_dir: Path, clip: Clip) -> None:
    pid = add(app_client, data_dir, clip("faces.mp4"))
    assert scan(app_client) == 1
    v = video(app_client, pid)
    assert (v.scan, v.scan_error, v.tries, v.duration_ms) == ("done", None, 0, 12000)
    assert v.position_ms == v.duration_ms
    with Session(engine_of(app_client)) as s:
        found = list(s.scalars(select(PhotoFace).where(PhotoFace.photo_id == pid)))
        assert len(found) == 2 and not any(f.confirmed for f in found)
        assert sorted(f.at_ms or 0 for f in found) == [0, 0]
        long, short = sorted((f.seconds or 0 for f in found), reverse=True)
        assert abs(long - 12) <= 4 and abs(short - 6) <= 4 and long > short
        for f in found:
            sample = s.get_one(FaceSample, f.sample_id)
            crop = cv2.imread(str(data_dir / sample.crop_path))
            assert crop is not None and crop.shape == (112, 112, 3)
            e = s.scalars(select(FaceEmbedding).where(FaceEmbedding.sample_id == sample.id)).one()
            assert e.model_id == faces.SFACE_ID
            assert np.linalg.norm(np.frombuffer(e.vector, np.float32)) == pytest.approx(1, abs=1e-5)
    assert work(data_dir) == []
    strip, poster = (picture(data_dir, pid, n) for n in ("strip.jpg", "preview.jpg"))
    assert (strip.width, strip.height) == (10 * 213, 160)
    assert (poster.width, poster.height) == (640, 480)


@needs_sface
def test_in_many_slices_as_in_one(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = add(app_client, data_dir, clip("faces.mp4"))
    scan(app_client)
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0)
    monkeypatch.setattr(video_scan, "SLICE_MS", 4000)
    cut = add(app_client, data_dir, clip("faces.mp4"))
    seen = []
    real = jobs._again

    def again(engine: Engine, job_id: str, owner: str) -> None:
        with Session(engine) as s:
            seen.append((video(app_client, cut).position_ms, s.get_one(Job, job_id).progress))
        real(engine, job_id, owner)

    monkeypatch.setattr(jobs, "_again", again)
    assert scan(app_client) == 5  # poster and strip, three slices, the end
    assert [p for p, _ in seen] == [0, 4000, 8000, 12000]
    assert rows(app_client, cut) == rows(app_client, whole)
    assert work(data_dir) == []


def die(monkeypatch: pytest.MonkeyPatch, where: Callable[[Path, int], bool], times: int) -> None:
    """The process dies `times` times where frames are read."""
    real, left = video_tools.frames, [times]

    def frames(src: Path, demuxer: str, start_ms: int, *a: Any) -> Any:
        if left[0] and where(src, start_ms):
            left[0] -= 1
            raise Killed
        return real(src, demuxer, start_ms, *a)

    monkeypatch.setattr(video_tools, "frames", frames)


@needs_sface
def test_a_crash_goes_on_where_it_was(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = add(app_client, data_dir, clip("faces.mp4"))
    scan(app_client)
    monkeypatch.setattr(video_scan, "SLICE_MS", 4000)
    pid = add(app_client, data_dir, clip("faces.mp4"))
    die(monkeypatch, lambda src, at: pid in str(src) and at == 4000, 1)
    assert scan(app_client) == 2
    assert (video(app_client, pid).scan, video(app_client, pid).tries) == ("done", 0)
    assert rows(app_client, pid) == rows(app_client, whole)


def test_a_second_crash_ends_it_and_the_next_one_runs(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = add(app_client, data_dir, clip("faces.mp4"), faces=False)
    good = add(app_client, data_dir, clip("h264_aac.mp4"), faces=False)
    die(monkeypatch, lambda src, _: bad in str(src), 2)
    assert scan(app_client) == 3
    v = video(app_client, bad)
    assert (v.scan, v.scan_error) == ("failed", "crashed")
    assert picture(data_dir, bad, "preview.jpg").width == 64  # the import's
    assert video(app_client, good).scan == "done"
    assert work(data_dir) == []


def test_a_broken_video_does_not_hold_up_the_next(
    app_client: TestClient, data_dir: Path, clip: Clip
) -> None:
    bad = add(app_client, data_dir, clip("faces.mp4"), faces=False)
    source = data_dir / "photos" / bad / "source.mp4"
    source.write_bytes(source.read_bytes()[:3000])
    good = add(app_client, data_dir, clip("h264_aac.mp4"), faces=False)
    assert scan(app_client) == 1
    v = video(app_client, bad)
    assert (v.scan, v.scan_error) == ("failed", "unreadable")
    assert video(app_client, good).scan == "done"


def test_without_faces_no_model_is_loaded(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no(*a: Any) -> Any:
        raise AssertionError

    monkeypatch.setattr(faces, "detect", no)
    monkeypatch.setattr(faces, "embed", no)
    pid = add(app_client, data_dir, clip("faces.mp4"), faces=False)
    scan(app_client)
    assert video(app_client, pid).scan == "done" and rows(app_client, pid) == []
    assert picture(data_dir, pid, "strip.jpg").height == 160
    assert picture(data_dir, pid, "preview.jpg").width == 640


def test_a_dvd_title_is_seen_to_its_end(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three recordings: the clock restarts twice."""
    pid = add(app_client, data_dir, clip("title.vob"), faces=False)
    seen: list[int] = []
    real = video_tools.frames

    def frames(*a: Any) -> Any:
        found = real(*a)
        seen.extend(at for at, _ in found)
        return found

    monkeypatch.setattr(video_tools, "frames", frames)
    scan(app_client)
    v = video(app_client, pid)
    assert v.scan == "done" and v.duration_ms
    assert abs(v.duration_ms - 10_000) < 500 and max(seen) >= 7_500


def test_a_rest_that_nobody_can_explain(app_client: TestClient, data_dir: Path, clip: Clip) -> None:
    """No broken video: it is looked through, and leaves as it is."""
    vob = clip("dvd_ac3.vob")
    with vob.open("ab") as f:
        f.write(b"\xff" * (2 << 20))
    pid = add(app_client, data_dir, vob, faces=False)
    assert video(app_client, pid).export_as == "mp4"
    scan(app_client)
    v = video(app_client, pid)
    assert (v.scan, v.scan_error, v.export_as) == ("done", None, "original")
    assert v.duration_ms and v.duration_ms > 5000


def test_a_long_video_is_jumped_through_for_its_strip(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_scan, "SLICE_MS", 4000)
    starts = []
    real = video_tools.frames

    def frames(src: Path, demuxer: str, start_ms: int, *a: Any) -> Any:
        starts.append(start_ms)
        if start_ms > 9000:  # a hole in the disc
            raise video_tools.VideoError("unreadable")
        return real(src, demuxer, start_ms, *a)

    monkeypatch.setattr(video_tools, "frames", frames)
    pid = add(app_client, data_dir, clip("faces.mp4"), faces=False)
    scan(app_client)
    assert starts == [600 + 1200 * i for i in range(10)]
    assert video(app_client, pid).scan == "done"
    assert picture(data_dir, pid, "strip.jpg").width == 10 * 213


def test_a_raw_mpeg_picture_stream(app_client: TestClient, data_dir: Path, clip: Clip) -> None:
    """No clock in it: it has a duration only after the remux."""
    vob, m2v = clip("title_1.vob"), data_dir.parent / "title.m2v"
    p = video_tools.probe(vob, "mpeg")
    args = ["-nostdin", "-v", "error", "-f", "mpeg", "-i", f"file:{vob}", "-map", "0:v:0"]
    args += ["-c", "copy", "-f", "rawvideo", f"file:{m2v}"]
    video_tools.run("ffmpeg", args, seconds=30, out_bytes=1 << 24, cwd=data_dir.parent)
    assert p.codec == "mpeg2video"
    pid = add(app_client, data_dir, m2v, faces=False)
    assert video(app_client, pid).container == "mpegvideo"
    scan(app_client)
    assert (video(app_client, pid).scan, video(app_client, pid).duration_ms) == ("done", 4000)


@pytest.mark.parametrize(
    ("seed", "leaves"), [(None, "mp4"), (20, "original"), (4, "original"), (526, "original")]
)
def test_a_film_with_wrong_bytes(
    app_client: TestClient, data_dir: Path, clip: Clip, seed: int | None, leaves: str
) -> None:
    film = clip("vcd.mpg")
    if seed is not None:
        wrong_bytes(film, seed)
    pid = add(app_client, data_dir, film, faces=False)
    before = picture(data_dir, pid, "preview.jpg").width
    scan(app_client)
    v = video(app_client, pid)
    assert (v.scan, v.export_as, v.audio_codecs) == ("done", leaves, ["mp2"])
    assert 7500 < (v.duration_ms or 0) <= 8200
    assert picture(data_dir, pid, "strip.jpg").width > 1000
    assert picture(data_dir, pid, "preview.jpg").width != before


def test_every_picture_of_a_slide_show_is_seen(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []
    monkeypatch.setattr(faces, "detect", lambda img: seen.append(img.width) or [])
    pid = add(app_client, data_dir, slide_show(clip("dvd_ac3.vob")))
    scan(app_client)
    v = video(app_client, pid)
    assert (v.scan, v.export_as, len(seen)) == ("done", "mp4", 3)


def test_faces_are_looked_for_in_a_film_with_wrong_bytes(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []
    monkeypatch.setattr(faces, "detect", lambda img: seen.append((img.width, img.height)) or [])
    pid = add(app_client, data_dir, wrong_bytes(clip("vcd.mpg"), 20))
    scan(app_client)
    assert video(app_client, pid).scan == "done"
    assert len(seen) >= 3 and set(seen) == {(384, 288)}


def test_the_poster_is_neither_black_nor_empty(tmp_path: Path) -> None:
    def save(name: str, a: np.ndarray[Any, Any]) -> Path:
        path = tmp_path / name
        pyvips.Image.new_from_array(a.astype(np.uint8)).jpegsave(str(path), Q=95)
        return path

    rng = np.random.default_rng(1)
    noise = rng.integers(-1, 2, (120, 160, 3))
    black = save("black.jpg", 12 + 12 * noise)  # the most detail, but nothing to see
    white = save("white.jpg", 240 + 14 * noise)
    flat = save("flat.jpg", np.full((120, 160, 3), 128))
    good = save("good.jpg", 128 + 5 * noise)
    assert video_scan.best([black, flat, good, white]) == good
    assert video_scan.best([black, white]) is None


@needs_sface
def test_looking_again_keeps_what_the_user_said(
    app_client: TestClient, data_dir: Path, clip: Clip
) -> None:
    pid = add(app_client, data_dir, clip("faces.mp4"))
    scan(app_client)
    with Session(engine_of(app_client)) as s, s.begin():
        s.add(Person(id="p1", name="Test"))
        s.flush()
        short, long = s.scalars(
            select(PhotoFace).where(PhotoFace.photo_id == pid).order_by(PhotoFace.seconds)
        )
        named, other = long.id, short.id
        s.get_one(FaceSample, long.sample_id).person_id = "p1"
        long.seconds, long.at_ms = 99, 99
        unnamed_crop = s.get_one(FaceSample, short.sample_id).crop_path
    for _ in range(2):
        job = app_client.post(f"/api/photos/{pid}/faces/detect")
        assert job.status_code == 202 and job.json()["kind"] == "video_scan"
        assert video(app_client, pid).scan == "waiting"
        scan(app_client)
    with Session(engine_of(app_client)) as s:
        found = {f.id: f for f in s.scalars(select(PhotoFace))}
        assert len(found) == 2 and named in found and other not in found
        assert (found[named].at_ms, found[named].seconds) == (0, 12)
        assert len(list(s.scalars(select(FaceSample)))) == 2
        assert len(list(s.scalars(select(FaceEmbedding)))) == 2
    assert not (data_dir / unnamed_crop).exists()
    assert len(list((data_dir / "faces").iterdir())) == 2


@needs_sface
def test_a_face_that_is_not_that_person_keeps_it(
    app_client: TestClient, data_dir: Path, clip: Clip
) -> None:
    """ "Not this person" is something the user said, too."""
    pid = add(app_client, data_dir, clip("faces.mp4"))
    scan(app_client)
    with Session(engine_of(app_client)) as s, s.begin():
        face = s.scalars(select(PhotoFace).limit(1)).one()
        face.rejected, kept = ["p9"], face.id
        faces.enqueue_detect(s, pid)
    scan(app_client)
    with Session(engine_of(app_client)) as s:
        assert s.get_one(PhotoFace, kept).rejected == ["p9"]
        assert len(list(s.scalars(select(PhotoFace)))) == 2


@needs_sface
def test_a_known_person_is_tagged(app_client: TestClient, data_dir: Path, clip: Clip) -> None:
    first = add(app_client, data_dir, clip("faces.mp4"))
    scan(app_client)
    with Session(engine_of(app_client)) as s, s.begin():
        s.add(Person(id="p1", name="Test"))
        s.flush()
        face = s.scalars(select(PhotoFace).order_by(PhotoFace.seconds.desc()).limit(1)).one()
        s.get_one(FaceSample, face.sample_id).person_id = "p1"
    assert first
    second = add(app_client, data_dir, clip("faces.mp4"))
    scan(app_client)
    with Session(engine_of(app_client)) as s:
        found = s.scalars(select(PhotoFace).where(PhotoFace.photo_id == second))
        assert {f.seconds: f.auto_person_id for f in found} == {12: "p1", 8: None}


@needs_sface
def test_another_face_model_starts_the_faces_again(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when it is changed after the last slice."""
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0)
    monkeypatch.setattr(video_scan, "SLICE_MS", 4000)
    real, active = faces.embed, ["first"]
    monkeypatch.setattr(faces, "active_model", lambda db: active[0])
    monkeypatch.setattr(faces, "embed", lambda db, m, crop: real(db, faces.SFACE_ID, crop))
    keep, seen = jobs._again, []

    def again(engine: Engine, job_id: str, owner: str) -> None:
        seen.append(video(app_client, pid).position_ms)
        if seen == [0, 4000]:
            active[0] = "second"
        elif seen[-1] == 12000 and active[0] == "second":
            active[0] = "third"
        keep(engine, job_id, owner)

    monkeypatch.setattr(jobs, "_again", again)
    pid = add(app_client, data_dir, clip("faces.mp4"))
    scan(app_client)
    assert seen == [0, 4000, 4000, 8000, 12000, 0, 4000, 8000, 12000]
    assert [r[1] for r in rows(app_client, pid)] in ([12, 8], [8, 12])
    with Session(engine_of(app_client)) as s:
        assert set(s.scalars(select(FaceEmbedding.model_id))) == {"third"}


def on_frames(monkeypatch: pytest.MonkeyPatch, do: Callable[[], object], at: int = 0) -> None:
    """`do` once while the frames from `at` ms are read."""
    real, done = video_tools.frames, []

    def frames(src: Path, demuxer: str, start_ms: int, *a: Any) -> Any:
        found = real(src, demuxer, start_ms, *a)
        if start_ms == at and not done:
            done.append(do())
        return found

    monkeypatch.setattr(video_tools, "frames", frames)


@pytest.mark.parametrize("scanned", ["waiting", "running"])
def test_a_better_copy_keeps_its_own_poster(
    app_client: TestClient,
    data_dir: Path,
    clip: Clip,
    monkeypatch: pytest.MonkeyPatch,
    scanned: str,
) -> None:
    """The file is exchanged while the old one is looked through."""
    pid = add(app_client, data_dir, clip("faces.mp4"), faces=False)
    folder = data_dir / "photos" / pid
    seen: list[tuple[bytes, bool]] = []

    def exchange() -> None:
        with Session(engine_of(app_client)) as s:
            o = s.get_one(PhotoOriginal, pid)
            shutil.copy(data_dir / str(o.source_path), folder / "better.mp4")
            o.source_path = f"photos/{pid}/better.mp4"
            s.execute(update(Video).values(scan=scanned))
            s.commit()
        (folder / "preview.jpg").write_bytes(b"better")

    real = video_scan._begin

    def begin(*a: Any) -> Any:
        seen.append(((folder / "preview.jpg").read_bytes(), (folder / "strip.jpg").exists()))
        return real(*a)

    monkeypatch.setattr(video_scan, "_begin", begin)
    on_frames(monkeypatch, exchange)
    scan(app_client)
    assert seen[1] == (b"better", False)
    assert video(app_client, pid).scan == "done"
    assert picture(data_dir, pid, "preview.jpg").width > 64


@pytest.mark.parametrize("at", [0, 4000])
def test_a_deleted_video_ends_quietly(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch, at: int
) -> None:
    """While its poster is made, and while faces are searched."""
    monkeypatch.setattr(faces, "embed", lambda *a: np.ones(128, np.float32) / 128**0.5)
    pid = add(app_client, data_dir, clip("faces.mp4"))
    if at:
        monkeypatch.setattr(video_scan, "SLICE_MS", 4000)
    on_frames(monkeypatch, lambda: app_client.delete(f"/api/photos/{pid}").raise_for_status(), at)
    assert scan(app_client) == 1
    with Session(engine_of(app_client)) as s:
        assert s.get(Photo, pid) is None and s.scalars(select(FaceSample)).all() == []
        assert s.scalars(select(Job.status)).one() == "done"
    assert work(data_dir) == [] and not (data_dir / "photos" / pid).exists()


@pytest.mark.parametrize("failed", [False, True])
def test_a_video_deleted_between_two_slices_leaves_nothing(
    app_client: TestClient,
    data_dir: Path,
    clip: Clip,
    monkeypatch: pytest.MonkeyPatch,
    failed: bool,
) -> None:
    """Its vectors and crops go at once, also when the job has failed and does not run again."""
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0)
    monkeypatch.setattr(video_scan, "SLICE_MS", 4000)
    vector: Any = np.ones(128, np.float32) / 128**0.5
    monkeypatch.setattr(faces, "embed", lambda *a: vector)
    pid = add(app_client, data_dir, clip("faces.mp4"))
    engine = engine_of(app_client)
    with Session(engine) as s, s.begin():
        video_scan.enqueue(s)
    for _ in range(2):  # poster and strip, one slice
        with pytest.raises(jobs.Again):
            video_scan.video_scan({})
    if failed:

        def down(*a: Any) -> Any:
            raise faces.EmbedError("runner_unreachable")

        monkeypatch.setattr(faces, "embed", down)
        with pytest.raises(jobs.JobError, match="runner_unreachable"):
            video_scan.video_scan({})
    assert (data_dir / "work" / pid / "faces.npz").exists()
    app_client.delete(f"/api/photos/{pid}").raise_for_status()
    assert work(data_dir) == []
    video_scan.video_scan({})
    assert work(data_dir) == [] and not list((data_dir / "photos").iterdir())


def test_a_video_deleted_as_its_step_begins(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = add(app_client, data_dir, clip("h264_aac.mp4"), faces=False)
    real, left = video_scan._next, [pid]

    def late(s: Session) -> str | None:
        found = real(s)
        if left:
            app_client.delete(f"/api/photos/{left.pop()}").raise_for_status()
            (data_dir / "work" / pid).mkdir(parents=True)  # what a dying step had just written
        return found

    monkeypatch.setattr(video_scan, "_next", late)
    video_scan.video_scan({})
    assert left == [] and work(data_dir) == []


def test_a_job_sweeps_what_no_video_needs(
    app_client: TestClient, data_dir: Path, clip: Clip
) -> None:
    """A process that was killed while its video was deleted; an export's folder is not ours."""
    add(app_client, data_dir, clip("h264_aac.mp4"), faces=False)
    for name in ("gone", "export-1"):
        (data_dir / "work" / name).mkdir(parents=True)
        (data_dir / "work" / name / "faces.npz").touch()
    scan(app_client)
    assert [p.name for p in work(data_dir)] == ["export-1"]


@pytest.mark.parametrize("times", [1, 2])
def test_too_little_memory(
    app_client: TestClient,
    data_dir: Path,
    clip: Clip,
    monkeypatch: pytest.MonkeyPatch,
    times: int,
) -> None:
    """Never the video's fault: once more later, then it waits for the user under that name."""
    pid = add(app_client, data_dir, clip("faces.mp4"), faces=False)
    good = add(app_client, data_dir, clip("h264_aac.mp4"), faces=False)
    real, left = video_tools.frames, [times]

    def frames(src: Path, *a: Any) -> Any:
        if pid in str(src) and left[0]:
            left[0] -= 1
            raise video_tools.VideoError("no_memory")
        return real(src, *a)

    monkeypatch.setattr(video_tools, "frames", frames)
    assert scan(app_client) == 2
    v = video(app_client, pid)
    assert (v.scan, v.scan_error) == (("done", None) if times == 1 else ("failed", "no_memory"))
    assert video(app_client, good).scan == "done" and work(data_dir) == []


def test_pictures_but_none_while_looking_for_faces(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not a video without people: nobody has looked."""
    pid = add(app_client, data_dir, clip("faces.mp4"))
    real = video_tools.frames

    def frames(src: Path, demuxer: str, start: int, seconds: int, dst: Path, codec: str) -> Any:
        if dst.name == "frames":
            raise video_tools.VideoError("unreadable")
        return real(src, demuxer, start, seconds, dst, codec)

    monkeypatch.setattr(video_tools, "frames", frames)
    scan(app_client)
    assert (video(app_client, pid).scan, video(app_client, pid).scan_error) == (
        "failed",
        "unreadable",
    )
    assert picture(data_dir, pid, "strip.jpg").height == 160


@needs_sface
def test_asked_again_while_the_faces_are_off(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run in hand is for nothing: the new request is served, with faces."""
    pid = add(app_client, data_dir, clip("faces.mp4"), faces=False)

    def ask() -> None:
        assert app_client.post(f"/api/photos/{pid}/faces/detect").status_code == 202

    on_frames(monkeypatch, ask)
    scan(app_client)
    assert video(app_client, pid).scan == "done" and len(rows(app_client, pid)) == 2


@needs_sface
def test_delete_all_face_data_stops_the_search(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a scan has collected goes too, and nothing brings it back; a video nobody has looked
    at yet is still looked at, as a photo is."""
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0)
    monkeypatch.setattr(video_scan, "SLICE_MS", 4000)
    done = add(app_client, data_dir, clip("faces.mp4"))
    scan(app_client)
    app_client.post(f"/api/photos/{done}/faces/detect")  # waits for its second look
    running = add(app_client, data_dir, clip("faces.mp4"))
    fresh = add(app_client, data_dir, clip("faces.mp4"))
    with Session(engine_of(app_client)) as s, s.begin():
        s.execute(update(Video).where(Video.photo_id == running).values(scan="running"))

    def drop() -> None:
        assert list((data_dir / "work" / running).glob("faces.npz"))
        app_client.delete("/api/faces-data").raise_for_status()
        assert not list((data_dir / "work").glob("*/faces.npz"))

    on_frames(monkeypatch, drop, at=4000)
    scan(app_client)
    assert [video(app_client, v).scan for v in (done, running, fresh)] == ["done"] * 3
    assert [len(rows(app_client, v)) for v in (done, running, fresh)] == [0, 0, 2]
    assert len(list((data_dir / "faces").iterdir())) == 2


def test_delete_all_face_data_between_two_slices(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0)
    monkeypatch.setattr(video_scan, "SLICE_MS", 4000)
    vector: Any = np.ones(128, np.float32) / 128**0.5
    monkeypatch.setattr(faces, "embed", lambda *a: vector)
    pid = add(app_client, data_dir, clip("faces.mp4"))
    for _ in range(2):  # poster and strip, one slice
        with pytest.raises(jobs.Again):
            video_scan.video_scan({})
    state = data_dir / "work" / pid / "faces.npz"
    assert state.exists()
    app_client.delete("/api/faces-data").raise_for_status()
    assert not state.exists()
    scan(app_client)
    assert video(app_client, pid).scan == "done" and rows(app_client, pid) == []
    assert work(data_dir) == [] and not (data_dir / "faces").exists()


@pytest.mark.parametrize("code", ["runner_key_missing", "runner_unreachable"])
def test_a_face_model_that_is_down_fails_the_job_not_the_video(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    def down(*a: Any) -> Any:
        raise faces.EmbedError(code)

    with monkeypatch.context() as m:
        m.setattr(faces, "embed", down)
        pid = add(app_client, data_dir, clip("faces.mp4"))
        with pytest.raises(jobs.JobError, match=code):
            scan(app_client)
    v = video(app_client, pid)
    assert (v.scan, v.tries, v.position_ms) == ("running", 0, 0)
    assert picture(data_dir, pid, "strip.jpg").height == 160  # those need no model
    with Session(engine_of(app_client)) as s:  # no second try by itself, it would fail for ever
        assert s.scalars(select(Job.status)).all() == ["failed"]
    monkeypatch.setattr(faces, "embed", lambda *a: np.ones(128, np.float32) / 128**0.5)
    scan(app_client)
    assert video(app_client, pid).scan == "done" and rows(app_client, pid)


def test_a_full_disk_fails_the_job_not_the_video(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = add(app_client, data_dir, clip("dvd_ac3.vob"), faces=False)
    with monkeypatch.context() as m:
        m.setattr(disc_store, "free", lambda data: 1 << 20)
        with pytest.raises(jobs.JobError, match="disk_full"):
            scan(app_client)
    assert (video(app_client, pid).scan, video(app_client, pid).tries) == ("running", 0)
    scan(app_client)
    assert video(app_client, pid).scan == "done"


@needs_sface
def test_no_write_lock_while_faces_are_embedded(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, asked = faces.embed, []

    def embed(db: Session, model_id: str, crop: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
        started = time.monotonic()
        with Session(engine_of(app_client)) as s, s.begin():
            s.add(Person(name=f"p{len(asked)}"))
        asked.append(time.monotonic() - started)
        return real(db, model_id, crop)

    monkeypatch.setattr(faces, "embed", embed)
    add(app_client, data_dir, clip("faces.mp4"))
    scan(app_client)
    assert asked and max(asked) < 2


@needs_sface
def test_low_memory_never_holds_two_models(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lean YuNet lives for one frame only, so SFace is what may still be there."""
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
    monkeypatch.setattr(video_scan, "SLICE_MS", 4000)
    held: list[tuple[str, int]] = []

    def watch(name: str) -> None:
        real = getattr(faces, name)

        def run(*a: Any) -> Any:
            if name == "detect":
                held.append((name, faces._load_sface.cache_info().currsize))
            found = real(*a)
            if name == "embed":
                held.append((name, faces._load_sface.cache_info().currsize))
            return found

        monkeypatch.setattr(faces, name, run)

    lowmem.release()
    watch("detect")
    watch("embed")
    add(app_client, data_dir, clip("faces.mp4"))
    scan(app_client)
    steps = [name for name, _ in itertools.groupby(held, key=lambda h: h[0])]
    assert steps[:4] == ["detect", "embed", "detect", "embed"]
    assert set(held) == {("detect", 0), ("embed", 1)}
    assert imaging._yunet.cache_info().currsize == faces._load_sface.cache_info().currsize == 0


@needs_sface
def test_vectors_are_those_of_a_photo_in_both_modes(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """People are found in videos and photos alike, so both store the same vector for a face."""
    add_frame, seen = video_faces.Clusters.add, []

    def watch(self: video_faces.Clusters, at: int, found: list[video_faces.Found]) -> None:
        seen.extend(found)
        add_frame(self, at, found)

    monkeypatch.setattr(video_faces.Clusters, "add", watch)
    modes = []
    for low in ("0", "1"):
        monkeypatch.setenv("IMMASCAN_LOW_MEMORY", low)
        lowmem.release()  # the model of the other mode
        pid = add(app_client, data_dir, clip("faces.mp4"))
        scan(app_client)
        with Session(engine_of(app_client)) as s:
            for f in seen:
                photo = faces.vector(s, f.crop)
                assert photo and photo[0] == faces.SFACE_ID
                assert np.array_equal(photo[1], f.vector)
            sample = select(PhotoFace.sample_id).where(PhotoFace.photo_id == pid)
            stored = s.scalars(select(FaceEmbedding).where(FaceEmbedding.sample_id.in_(sample)))
            assert {e.model_id for e in stored} == {faces.SFACE_ID}
        modes.append(np.array([f.vector for f in seen]))
        seen.clear()
    lowmem.release()
    assert len(modes[0]) > 6 and np.sum(modes[0] * modes[1], axis=1).min() > 0.999


def test_the_most_faces_of_one_frame(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crowd does not fill the memory: the largest faces are taken."""
    crowd = [
        ({"x": i / 100, "y": 0.0, "w": (i + 1) / 100, "h": 0.1}, np.zeros((112, 112, 3), np.uint8))
        for i in range(50)
    ]
    added: list[list[video_faces.Found]] = []
    monkeypatch.setattr(faces, "detect", lambda img: crowd)
    monkeypatch.setattr(faces, "embed", lambda *a: np.ones(128, np.float32) / 128**0.5)
    monkeypatch.setattr(video_faces.Clusters, "add", lambda self, at, found: added.append(found))
    monkeypatch.setattr(video_faces.Clusters, "finish", lambda self, who: [])
    add(app_client, data_dir, clip("faces.mp4"))
    scan(app_client)
    assert {len(f) for f in added} == {video_scan.FACES}
    assert min(f.box["w"] for f in added[0]) == pytest.approx(0.31)


def test_a_scan_goes_before_the_next_slice(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = engine_of(app_client)
    with Session(engine) as s, s.begin():
        video_scan.enqueue(s)
        s.add(Job(kind="scan_split", payload={}))
    got = [claim(engine, "api", Job.id.is_not(None)) for _ in range(2)]
    assert [g and g[1] for g in got] == ["scan_split", "video_scan"]


def test_one_job_for_all_videos(app_client: TestClient, data_dir: Path, clip: Clip) -> None:
    """A second one that is open anyway (a retry) has nothing to do."""
    pid = add(app_client, data_dir, clip("h264_aac.mp4"), faces=False)
    engine = engine_of(app_client)
    with Session(engine) as s, s.begin():
        first = video_scan.enqueue(s).id
        assert video_scan.enqueue(s).id == first
        late = Job(kind="video_scan", payload={}, status="running", owner="api:2")
        s.add(late)
        s.flush()
        late_id = late.id
    video_scan.video_scan({"_job": [late_id, "api:2"]})
    with Session(engine) as s:
        assert s.get_one(Job, late_id).status == "done"
    assert video(app_client, pid).scan == "waiting"


def test_a_lost_run_keeps_nothing(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = add(app_client, data_dir, clip("h264_aac.mp4"), faces=False)

    def lose() -> None:
        with Session(engine_of(app_client)) as s, s.begin():
            s.execute(update(Job).values(status="queued", owner=None))

    on_frames(monkeypatch, lose)
    with Session(engine_of(app_client)) as s, s.begin():
        job = video_scan.enqueue(s)
        job.status, job.owner = "running", "api:1"  # type: ignore[assignment]
        job_id = job.id
    with pytest.raises(jobs.JobLost):
        video_scan.video_scan({"_job": [job_id, "api:1"]})
    assert video(app_client, pid).duration_ms is None


def test_start_goes_on_and_sweeps(app_client: TestClient, data_dir: Path, clip: Clip) -> None:
    ids = [add(app_client, data_dir, clip("h264_aac.mp4"), faces=False) for _ in range(2)]
    engine = engine_of(app_client)
    with Session(engine) as s, s.begin():
        s.execute(update(Video).where(Video.photo_id == ids[0]).values(scan="running"))
    for name in (*ids, "gone", "export-1"):
        (data_dir / "work" / name).mkdir(parents=True)
    video_scan.sweep(engine)
    assert [p.name for p in work(data_dir)] == [ids[0]]
    video_scan.resume(engine)
    video_scan.resume(engine)
    with Session(engine) as s:
        assert s.scalars(select(Job.kind)).all() == ["video_scan"]


@pytest.mark.parametrize(("low", "default"), [("0", True), ("1", False)])
def test_the_setting(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch, low: str, default: bool
) -> None:
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", low)
    url = "/api/settings/video_faces"
    assert app_client.get(url).json() == {"enabled": default, "default": default}
    for enabled in (not default, default):
        answer = {"enabled": enabled, "default": default}
        assert app_client.put(url, json={"enabled": enabled}).json() == answer
        assert app_client.get(url).json() == answer
        with Session(engine_of(app_client)) as s:
            assert video_scan.wanted(s) is enabled
    assert app_client.put(url, json={"enabled": 3}).status_code == 422
