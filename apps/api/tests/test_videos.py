"""Videos inside the app (m37): what the photo routes say and refuse, the file, the strip, a new
look, and that no job for photos ever takes one."""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from immascan_api import (
    analyse,
    cleanup,
    disc_photos,
    embeddings,
    jobs,
    lowmem,
    originals,
    restore,
    video_import,
)
from immascan_api.main import create_app
from immascan_api.models import (
    FaceSample,
    Job,
    KnownFile,
    Photo,
    PhotoFace,
    PhotoOriginal,
    Setting,
    Video,
)
from sqlalchemy import select, update
from test_disc_photos import Bench, detail, plain, sha
from test_video_import import Clip, film, named_face, rows

JPEG = "image/jpeg"


@pytest.fixture
def bench(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch, clip: Clip
) -> Bench:
    monkeypatch.setattr(jobs, "_claim", lambda *a: None)
    monkeypatch.setattr(disc_photos, "WAIT_SECONDS", 0.0)
    return Bench(app_client, data_dir)


def take(bench: Bench, clip: Clip, *names: str, photos: int = 0) -> list[str]:
    """Import these clips and so many photos; the ids of the videos in this order."""
    clips = [film(f"Films/{n}", clip(n).read_bytes()) for n in names]
    bench.run(bench.disc(*plain(photos), *clips))
    found = rows(bench)
    return [found[f"Films/{n}"][0].id for n in names]


def video(bench: Bench, photo_id: str) -> dict[str, Any]:
    return dict(bench.client.get(f"/api/photos/{photo_id}").json()["video"])


def change(bench: Bench, photo_id: str, **values: Any) -> None:
    with bench.db() as s:
        s.execute(update(Video).where(Video.photo_id == photo_id).values(**values))
        s.commit()


def scan(bench: Bench) -> None:
    while bench.turn("video_scan"):
        pass


def test_what_the_app_says_about_a_video(bench: Bench, clip: Clip) -> None:
    client = bench.client
    pid, wide = take(bench, clip, "h264_aac.mp4", "dvd_ac3.vob", photos=1)
    out = {p["id"]: p for p in client.get("/api/photos").json()["items"]}
    assert sorted(p["media"] for p in out.values()) == ["photo", "video", "video"]
    assert [p["video"] for p in out.values() if p["media"] == "photo"] == [None]
    assert out[pid]["rendered"] and out[pid]["original"]["name"] == "h264_aac.mp4"
    assert out[pid]["video"] == {
        "duration_ms": None, "width": 160, "height": 120, "container": "mov", "codec": "h264",
        "playable": True, "strip": False, "export_as": "mp4", "subtitles": False,
        "scan": "waiting", "progress": 0.0, "scan_error": None, "faces": True,
    }  # fmt: skip
    # as it is shown, not as it is stored
    rect = out[wide]["rect"]
    assert out[wide]["video"]["width"] == round(rect["w"])
    change(bench, pid, scan="running", duration_ms=6000, position_ms=1500)
    assert (video(bench, pid)["progress"], video(bench, pid)["strip"]) == (0.25, True)
    change(bench, pid, scan="failed", scan_error="crashed")
    assert (video(bench, pid)["scan"], video(bench, pid)["scan_error"]) == ("failed", "crashed")


def test_a_look_whose_job_failed_is_not_going_on(bench: Bench, clip: Clip) -> None:
    """The disk was full, or the user ended it: nobody is at work."""
    [pid] = take(bench, clip, "h264_aac.mp4")
    [other] = take(bench, clip, "phone.3gp")

    def ended(*kinds: str) -> str:
        with bench.db() as s:
            s.execute(update(Job).values(status="failed"))
            s.execute(update(Job).where(Job.kind.in_(kinds)).values(status="queued"))
            s.commit()
        return str(video(bench, pid)["scan"])

    for state in ("waiting", "running"):
        change(bench, pid, scan=state)
        assert ended("video_scan") == state
        assert ended("disc_import") == state  # it queues the look when it ends
        assert ended() == "failed"
    change(bench, other, scan="done")
    assert video(bench, other)["scan"] == "done"
    r = bench.client.post(f"/api/photos/{pid}/video/scan", json={"faces": True})
    assert (r.status_code, video(bench, pid)["scan"]) == (202, "running")  # goes on


@pytest.mark.parametrize("variant", ["original", "render", "preview"])
def test_the_picture_of_a_video_is_its_poster(bench: Bench, clip: Clip, variant: str) -> None:
    [pid] = take(bench, clip, "h264_aac.mp4")
    r = bench.client.get(f"/api/photos/{pid}/image?variant={variant}")
    assert (r.status_code, r.headers["content-type"]) == (200, JPEG)
    assert r.content == (bench.data / "photos" / pid / "preview.jpg").read_bytes()


def test_the_strip(bench: Bench, clip: Clip) -> None:
    [pid] = take(bench, clip, "h264_aac.mp4", photos=1)
    url = f"/api/photos/{pid}/strip"
    assert detail(bench.client.get(url)) == (404, "no_strip")
    change(bench, pid, scan_faces=False)
    scan(bench)
    r = bench.client.get(url)
    assert (r.status_code, r.headers["content-type"], r.content[:2]) == (200, JPEG, b"\xff\xd8")
    out = video(bench, pid)
    assert (out["strip"], out["scan"], out["progress"], out["faces"]) == (True, "done", 1.0, False)
    photo = next(p.id for p in bench.photos() if p.media == "photo")
    assert detail(bench.client.get(f"/api/photos/{photo}/strip")) == (404, "not_a_video")
    assert detail(bench.client.get("/api/photos/nope/strip")) == (404, "photo_not_found")


def test_the_file_of_a_video(bench: Bench, clip: Clip) -> None:
    names = ["h264_aac.mp4", "dvd_ac3.vob", "wmv2.wmv", "xvid_packed.avi", "avchd.mts"]
    client, ids = bench.client, take(bench, clip, *names, photos=1)
    for name, pid in zip(names, ids, strict=True):
        body = clip(name).read_bytes()
        r = client.get(f"/api/photos/{pid}/video")
        assert (r.status_code, r.content) == (200, body)
        assert r.headers["x-content-type-options"] == "nosniff"
        plays = name == "h264_aac.mp4"
        assert video(bench, pid)["playable"] is plays
        assert r.headers["content-type"] == ("video/mp4" if plays else "application/octet-stream")
        attached = f'attachment; filename="{name}"'
        assert r.headers.get("content-disposition", "inline").startswith(
            "inline" if plays else attached
        )
        r = client.get(f"/api/photos/{pid}/video?download=true")
        assert (r.content, r.headers["content-disposition"]) == (body, attached)
        r = client.get(f"/api/photos/{pid}/video", headers={"Range": "bytes=100-199"})
        assert (r.status_code, r.content) == (206, body[100:200])
        assert r.headers["content-range"] == f"bytes 100-199/{len(body)}"
    photo = next(p.id for p in bench.photos() if p.media == "photo")
    assert detail(client.get(f"/api/photos/{photo}/video")) == (404, "not_a_video")
    assert detail(client.get("/api/photos/nope/video")) == (404, "photo_not_found")


def test_a_name_from_the_disc_in_the_download(bench: Bench, clip: Clip) -> None:
    [pid] = take(bench, clip, "wmv2.wmv")
    with bench.db() as s:
        s.get_one(PhotoOriginal, pid).path = 'a/Ayşe "\r\nX: y.wmv'
        s.commit()
    r = bench.client.get(f"/api/photos/{pid}/video")
    assert "x" not in r.headers and r.headers["content-disposition"].isascii()
    assert "Ay%C5%9Fe" in r.headers["content-disposition"]


def test_only_a_session_sees_a_video(bench: Bench, clip: Clip) -> None:
    [pid] = take(bench, clip, "h264_aac.mp4")
    bench.client.cookies.clear()
    for route in ("video", "strip"):
        assert bench.client.get(f"/api/photos/{pid}/{route}").status_code == 401


def test_looking_through_it_again(bench: Bench, clip: Clip) -> None:
    client, [pid] = bench.client, take(bench, clip, "h264_aac.mp4", photos=1)
    url = f"/api/photos/{pid}/video/scan"
    assert detail(client.post(url, json={"faces": True})) == (409, "video_busy")  # it waits already
    r = client.post(url, json={"faces": False})  # in another way: that is a change
    assert (r.status_code, r.json()["kind"]) == (202, "video_scan")
    assert bench.jobs("video_scan") == ["queued"] and video(bench, pid)["faces"] is False
    scan(bench)
    assert video(bench, pid)["scan"] == "done"
    assert client.post(url, json={"faces": True}).status_code == 202
    assert (video(bench, pid)["scan"], video(bench, pid)["faces"]) == ("waiting", True)
    with bench.db() as s:  # its job failed: nobody is at work
        s.execute(update(Job).where(Job.kind == "video_scan").values(status="failed"))
        s.commit()
    assert client.post(url, json={"faces": True}).status_code == 202
    assert bench.jobs("video_scan")[-1] == "queued"
    for bad in ({}, {"faces": 1}, {"faces": True, "x": 1}):
        assert client.post(url, json=bad).status_code == 422
    photo = next(p.id for p in bench.photos() if p.media == "photo")
    r = client.post(f"/api/photos/{photo}/video/scan", json={"faces": True})
    assert detail(r) == (404, "not_a_video")


def test_what_a_video_cannot_have(bench: Bench, clip: Clip) -> None:
    client, [pid] = bench.client, take(bench, clip, "h264_aac.mp4")
    with bench.db() as s:
        named, _ = named_face(bench, s.get_one(Photo, pid))
        before = s.scalar(select(PhotoFace.id).where(PhotoFace.sample_id == named))
    colour, dust = restore.ColourOut().model_dump(), {"enabled": True, "approved": False}
    no = (409, "not_for_video")
    for body in ({"rotation": 90}, {"colour": colour}, {"dust": dust}):
        assert detail(client.patch(f"/api/photos/{pid}", json=body | {"description": "x"})) == no
    box = {"x": 0.2, "y": 0.2, "w": 0.3, "h": 0.3}
    assert detail(client.get(f"/api/photos/{pid}/dustmask")) == no
    assert detail(client.put(f"/api/photos/{pid}/dustmask", content=b"\x89PNG\r\n\x1a\n")) == no
    assert detail(client.post(f"/api/photos/{pid}/faces", json={"box": box})) == no
    # its picture would be cut from the poster, not from the frame that the box is in
    assert detail(client.patch(f"/api/faces/{before}", json={"box": box})) == no
    with bench.db() as s:
        p = s.get_one(Photo, pid)
        assert (p.rotation, p.description, p.dust) == (0, None, None)
        assert (p.colour, len(s.scalars(select(PhotoFace)).all())) == ({"enabled": False}, 2)
    assert bench.jobs("photo_render") == bench.jobs("photo_dust") == []


def test_faces_of_a_video_by_their_time_on_screen(bench: Bench, clip: Clip) -> None:
    client, [pid] = bench.client, take(bench, clip, "h264_aac.mp4")
    with bench.db() as s:
        samples = named_face(bench, s.get_one(Photo, pid))
        for sample, at, seconds in zip(samples, (500, 2000), (4, 10), strict=True):
            where = PhotoFace.sample_id == sample
            s.execute(update(PhotoFace).where(where).values(at_ms=at, seconds=seconds))
        s.commit()
    found = client.get(f"/api/photos/{pid}/faces").json()
    assert [(f["at_ms"], f["seconds"]) for f in found] == [(2000, 10), (500, 4)]
    r = client.patch(f"/api/faces/{found[0]['id']}", json={"person_id": found[1]["person_id"]})
    assert (r.status_code, r.json()["seconds"]) == (200, 10)
    r = client.post(f"/api/photos/{pid}/faces/detect")
    assert (r.status_code, r.json()["kind"]) == (202, "video_scan")
    assert bench.jobs("photo_faces") == []


def test_date_place_and_ready_for_both(bench: Bench, clip: Clip) -> None:
    [pid] = take(bench, clip, "h264_aac.mp4", photos=1)
    ids = [p.id for p in bench.photos()]
    day = {"kind": "exact", "from": "2004-08-14", "to": "2004-08-14"}
    place = {"name": "Bursa", "lat": 40.18, "lon": 29.06}
    body = {"ids": ids, "date": day, "place": place, "status": "ready"}
    out = bench.client.patch("/api/photos", json=body).json()
    assert [(p["date"]["from"], p["place"]["name"], p["status"]) for p in out] == [
        ("2004-08-14", "Bursa", "ready"),
    ] * 2  # fmt: skip
    r = bench.client.patch(f"/api/photos/{pid}", json={"original": "dismiss", "description": "Sea"})
    assert (r.status_code, r.json()["description"], r.json()["hint_open"]) == (200, "Sea", False)
    assert bench.client.post("/api/albums/default/photos", json={"ids": ids}).status_code == 200


def test_no_job_for_photos_takes_a_video(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also with colour and dust on, and at a start of the app with another embedding model."""
    for key in ("auto_colour", "auto_dust"):
        with bench.db() as s:
            s.merge(Setting(key=key, value=True))
            s.commit()
    [pid] = take(bench, clip, "h264_aac.mp4", photos=1)
    while bench.turn(analyse.KIND):
        pass
    monkeypatch.setattr(embeddings, "available", lambda: True)
    with TestClient(create_app()):
        pass
    with bench.db() as s:
        state = {p.media: p.original.analysed for p in s.scalars(select(Photo)) if p.original}
        assert state["video"] == analyse.DONE
        assert analyse.phase(state["photo"]) == analyse.WAITING  # the model is new to it
        analyse.again(s, [pid])
        s.commit()
        assert s.get_one(PhotoOriginal, pid).analysed == analyse.DONE
        kinds = set(s.scalars(select(Job.kind)))
        about = set(s.scalars(select(Job.payload["photo_id"].as_string())))
    assert not kinds & {"photo_render", "photo_ocr", "photo_dust", "photo_faces"}
    assert pid not in about
    out = bench.client.get(f"/api/photos/{pid}").json()
    assert (out["printed_pending"], out["rendered"]) == (False, True)  # Review need not wait


@pytest.mark.parametrize("how", ["delete", "cleanup"])
def test_a_video_goes_with_all_its_files(bench: Bench, clip: Clip, how: str) -> None:
    [pid] = take(bench, clip, "h264_aac.mp4")
    change(bench, pid, scan_faces=False)
    scan(bench)
    work = bench.data / "work" / pid
    work.mkdir(parents=True)
    (work / "faces.npz").write_bytes(b"x")
    folder = bench.data / "photos" / pid
    assert (folder / "strip.jpg").is_file()
    with bench.db() as s:
        named, other = named_face(bench, s.get_one(Photo, pid))
        crops = [s.get_one(FaceSample, i).crop_path for i in (named, other)]
        if how == "cleanup":
            digest = sha(clip("h264_aac.mp4").read_bytes())
            s.add(KnownFile(sha256=digest, why="exported"))
            s.get_one(Photo, pid).status = "exported"
            s.commit()
            assert cleanup.clear_photos(s, bench.data, [pid]) == 1
    if how == "delete":
        assert bench.client.delete(f"/api/photos/{pid}").status_code == 204
    assert not folder.exists() and not work.exists()
    with bench.db() as s:
        assert s.scalars(select(Video.photo_id)).all() == []
        assert s.scalars(select(FaceSample.id)).all() == [named]
        why = s.scalars(select(KnownFile.why)).all()
        assert why == ["exported" if how == "cleanup" else "deleted"]
    assert [(bench.data / c).exists() for c in crops] == [True, False]


def test_a_copy_does_not_hold_the_turn_of_heavy_jobs(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A login waits for it, and the copy of a film takes minutes on a small machine."""
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
    seen: list[tuple[str, bool]] = []

    def watch(owner: Any, name: str) -> None:
        real = getattr(owner, name)

        def run(*args: Any) -> Any:
            try:
                with lowmem.turn(0, or_busy=True):
                    seen.append((name, False))
            except lowmem.Busy:
                seen.append((name, True))
            return real(*args)

        monkeypatch.setattr(owner, name, run)

    watch(disc_photos._Import, "copy")
    watch(video_import, "make")
    watch(originals.Decoder, "picture")
    take(bench, clip, "h264_aac.mp4", photos=1)
    assert seen == [("copy", True), ("picture", True), ("copy", False), ("make", True)]
