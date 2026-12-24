"""Importing the videos of a read disc (m37)."""

import errno
import os
import shutil
import struct
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import (
    analyse,
    cleanup,
    disc_files,
    disc_photos,
    disc_store,
    discs,
    exiftool,
    jobs,
    lowmem,
    originals,
    video_export,
    video_import,
    video_tools,
)
from immascan_api.jobs import JobError
from immascan_api.models import (
    Album,
    Disc,
    DiscFile,
    FaceSample,
    Job,
    KnownFile,
    Person,
    Photo,
    PhotoFace,
    PhotoOriginal,
    Video,
)
from immascan_api.transports import MIME
from sqlalchemy import insert, select, update
from test_disc_photos import (
    KILLED,
    MTIME,
    Bench,
    Killed,
    detail,
    export,
    face,
    on_decode,
    plain,
    reread,
    sha,
)

Clip = Callable[[str], Path]
VIDEO: dict[str, Any] = {"kind": "video"}


@pytest.fixture
def bench(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch, clip: Clip
) -> Bench:
    monkeypatch.setattr(jobs, "_claim", lambda *a: None)
    monkeypatch.setattr(disc_photos, "WAIT_SECONDS", 0.0)
    return Bench(app_client, data_dir)


def film(name: str, body: bytes, **row: Any) -> tuple[str, bytes, dict[str, Any]]:
    return name, body, VIDEO | {"item": name} | row


def title(*parts: bytes, numbers: tuple[int, ...] = (1, 2, 3)) -> list[Any]:
    """The files of a title set; the first has the hash of all."""
    names = [f"VIDEO_TS/VTS_01_{n}.VOB" for n in numbers]
    rows = [film(n, p, item=names[0], sha256=None) for n, p in zip(names, parts, strict=True)]
    rows[0][2]["sha256"] = sha(b"".join(parts))
    return rows


def holes(body: bytes, *bad: tuple[int, int]) -> tuple[bytes, dict[str, Any]]:
    """A read with these holes, and its row."""
    out = bytearray(body)
    for at, n in bad:
        out[at : at + n] = bytes(n)
    row = {"bad": [list(b) for b in bad], "damaged_bytes": sum(n for _, n in bad)}
    return bytes(out), row | {"sha256": sha(bytes(out))}


def rows(bench: Bench) -> dict[str, tuple[Photo, Video]]:
    """The imported videos by their path on the disc."""
    with bench.db() as s:
        found = s.scalars(select(Photo).where(Photo.media == "video")).all()
        return {p.original.path: (p, p.video) for p in found if p.original and p.video}


def files(bench: Bench, photo: Photo) -> set[str]:
    return {f.name for f in (bench.data / "photos" / photo.id).iterdir()}


def counts(out: dict[str, Any]) -> dict[str, int]:
    return {k: n for k, n in out["videos"].items() if n and k != "new_bytes"}


def poster(bench: Bench, photo: Photo) -> pyvips.Image:
    return pyvips.Image.new_from_file(str(bench.data / photo.master_path)).copy_memory()


def test_photos_a_title_and_a_film(bench: Bench, clip: Clip) -> None:
    parts = [clip(f"title_{n}.vob").read_bytes() for n in (1, 2, 3)]
    avi, joined = clip("xvid_packed.avi").read_bytes(), b"".join(parts)
    menu = ("VIDEO_TS/VIDEO_TS.VOB", b"menu", VIDEO | {"sha256": None})
    disc = bench.disc(*plain(2), *title(*parts), menu, film("Films/Yaz.AVI", avi))
    out = bench.get(disc)
    assert (out["new"], counts(out)) == (2, {"new": 2})
    assert out["videos"]["new_bytes"] == len(joined) + len(avi)

    out = bench.run(disc, videos=False)
    assert (out["import"]["added"], out["import"]["videos_total"], rows(bench)) == (2, 0, {})
    assert (counts(out), out["finished"]) == ({"new": 2}, False)
    assert bench.jobs("video_scan") == []

    assert bench.start(disc)["import"]["videos_total"] == 2
    out = bench.finish(disc)["import"]
    assert (out["total"], out["added"], out["videos_total"], out["videos_added"]) == (0, 0, 2, 2)
    assert counts(bench.get(disc)) == {"known": 2}
    assert detail(bench.post(disc)) == (409, "nothing_to_import")
    assert bench.jobs("video_scan") == ["queued"]
    assert bench.jobs("photo_analyse") == ["queued"]  # for the photos
    assert bench.jobs("photo_render") == []

    found = rows(bench)
    assert set(found) == {"VIDEO_TS/VTS_01_1.VOB", "Films/Yaz.AVI"}
    photo, video = found["VIDEO_TS/VTS_01_1.VOB"]
    o = photo.original
    assert o is not None
    name = f"video-{sha(joined)[:12]}.vob"
    assert (o.source_path, o.format) == (f"photos/{photo.id}/{name}", "vob")
    assert (bench.data / str(o.source_path)).read_bytes() == joined
    assert files(bench, photo) == {name, "preview.jpg"}
    assert (o.sha256, o.size, o.width, o.height, o.orientation) == (
        sha(joined), len(joined), 160, 120, 1,
    )  # fmt: skip
    assert (o.bad, o.damaged_bytes, o.analysed) == ([], 0, analyse.DONE)
    assert (o.file_date, o.taken_at, photo.status) == (MTIME[:10], None, "ready")
    assert (photo.colour, photo.phash, photo.render_path) == ({"enabled": False}, None, None)
    assert (video.container, video.video_codec, video.export_as) == ("mpeg", "mpeg2video", "mp4")
    assert (video.audio_codecs, video.interlaced, video.scan) == (["ac3"], True, "waiting")
    assert (video.scan_faces, video.duration_ms) == (True, None)
    img = poster(bench, photo)
    assert (img.width, img.height) == (round(photo.rect["w"]), round(photo.rect["h"]))
    assert img.deviate() > 20  # a frame, not the grey one
    assert found["Films/Yaz.AVI"][1].container == "avi"


def test_an_album_that_corrects_colours_leaves_videos_alone(bench: Bench, clip: Clip) -> None:
    with bench.db() as s:
        album = Album(name="Yaz", presets={"disc_colour": True})
        s.add(album)
        s.commit()
        album_id = album.id
    disc = bench.disc(*plain(1), film("a.avi", clip("xvid_packed.avi").read_bytes()))
    bench.run(disc, album_id=album_id)
    assert [p.colour for p in bench.photos()] == [None, {"enabled": False}]
    assert {p.album_id for p in bench.photos()} == {album_id}


def test_a_known_video_is_not_taken_again(bench: Bench, clip: Clip) -> None:
    avi = clip("xvid_packed.avi").read_bytes()
    one = bench.disc(film("a.avi", avi))
    two = bench.disc(film("backup/b.avi", avi), film("c.vob", clip("dvd_ac3.vob").read_bytes()))
    assert bench.client.get("/api/discs/photos").json()["discs"][1]["new_videos"] == 2
    bench.run(one)
    assert counts(bench.get(two)) == {"known": 1, "new": 1}
    [(photo, _)] = rows(bench).values()
    assert not bench.get(one)["finished"]
    with bench.db() as s:  # exported, cleaned up, and the disc deleted
        s.add(KnownFile(sha256=sha(avi), why="exported"))
        s.get_one(Photo, photo.id).status = "exported"
        s.commit()
        assert bench.get(one)["finished"]
        assert cleanup.clear_photos(s, bench.data, [photo.id]) == 1
    assert not (bench.data / "photos" / photo.id).exists()
    assert bench.get(one)["finished"]
    assert bench.client.delete(f"/api/discs/{one}").status_code == 204
    out = bench.run(two)
    assert (out["import"]["videos_added"], counts(out), out["finished"]) == (1, {"known": 2}, False)
    assert set(rows(bench)) == {"c.vob"}


def test_a_deleted_video_is_taken_only_when_asked_for(bench: Bench, clip: Clip) -> None:
    disc = bench.disc(film("a.avi", clip("xvid_packed.avi").read_bytes()))
    bench.run(disc)
    [(photo, _)] = rows(bench).values()
    assert bench.client.delete(f"/api/photos/{photo.id}").status_code == 204
    assert counts(bench.get(disc)) == {"deleted": 1}
    assert detail(bench.post(disc)) == (409, "nothing_to_import")
    assert bench.run(disc, with_deleted=True)["import"]["videos_added"] == 1


def test_files_that_are_no_video(bench: Bench, clip: Clip) -> None:
    broken = clip("h264_aac.mp4").read_bytes()[:40_000]  # its index was at the end
    text = b"[settings]\r\nname=value\r\n" * 300
    empty_start, row = holes(clip("dvd_ac3.vob").read_bytes(), (0, 4096))
    disc = bench.disc(
        film("setup.dat", text), film("broken.mp4", broken), film("text.avi", text + b"x"),
        film("MPEGAV/AVSEQ01.DAT", empty_start, **row), film("empty.avi", b"", sha256=None),
        film("lost.avi", b"lost", sha256=None, damaged_bytes=4),
    )  # fmt: skip
    out = bench.run(disc)
    assert (out["import"]["videos_failed"], out["import"]["status"]) == (3, "done")
    assert out["import"]["videos_total"] == 3
    assert bench.errors(disc) == {
        "setup.dat": "not_video", "broken.mp4": "unreadable", "text.avi": "unreadable",
        "MPEGAV/AVSEQ01.DAT": "unreadable", "empty.avi": None, "lost.avi": None,
    }  # fmt: skip
    assert counts(out) == {"failed": 3, "lost": 1} and not rows(bench)
    assert detail(bench.post(disc)) == (409, "nothing_to_import")
    listed = bench.client.get(f"/api/discs/{disc}/files").json()
    file_id = next(f["id"] for f in listed["items"] if f["path"] == "broken.mp4")
    assert bench.client.get(f"/api/discs/{disc}/files/{file_id}?item=true").content == broken


def test_films_under_the_names_of_camcorders(bench: Bench, clip: Clip) -> None:
    """A disc is offered for deletion when its films are here, so all of them count."""
    ps, ts, dv = (clip(n).read_bytes() for n in ("dvd_ac3.vob", "avchd.mts", "dv.dv"))
    disc = bench.disc(
        *(film(f"SD_VIDEO/MOV001.{ending}", body) for ending, body in (
            ("MOD", ps), ("TOD", ts), ("dif", dv), ("divx", clip("divx3.avi").read_bytes()),
            ("3g2", clip("phone.3gp").read_bytes()), ("ts", ts + bytes(188)),
        )),
        film("old.flv", b"FLV\x01\x05" + bytes(5000)), film("old.rm", b".RMF" + bytes(5000)),
    )  # fmt: skip
    out = bench.run(disc)
    assert {p.partition(".")[2]: v.container for p, (_, v) in rows(bench).items()} == {
        "MOD": "mpeg", "TOD": "mpegts", "dif": "dv", "divx": "avi", "3g2": "mov", "ts": "mpegts",
    }  # fmt: skip
    # another program may play these: the disc stays
    assert bench.errors(disc)["old.flv"] == bench.errors(disc)["old.rm"] == "unreadable"
    assert (counts(out), out["finished"]) == ({"known": 6, "failed": 2}, False)
    # whatever an original is sent as, a target hears that it is a video
    assert all(MIME[e].startswith("video/") for e in video_export.ENDINGS.values())


def test_only_what_is_no_video_does_not_hold_up_the_end(bench: Bench, clip: Clip) -> None:
    avi = clip("xvid_packed.avi").read_bytes()
    with bench.db() as s:
        s.add(KnownFile(sha256=sha(avi), why="exported"))
        s.commit()

    def finished(*more: Any) -> bool:
        return bool(bench.get(bench.disc(film("a.avi", avi), *more))["finished"])

    assert finished()
    assert finished(film("x.dat", b"text", import_error="not_video"))
    assert not finished(film("x.avi", b"x", import_error="unreadable"))
    assert not finished(film("x.avi", b"x", sha256=None))
    assert not finished(film("x.avi", b"x", sha256=None, damaged_bytes=1))
    hurt, row = holes(avi, (90_000, 2048))
    with bench.db() as s:
        s.add(KnownFile(sha256=row["sha256"], why="exported"))
        s.commit()
    assert not finished(film("x.avi", hurt, **row))  # another read may bring more


def test_what_else_is_on_a_finished_disc(bench: Bench) -> None:
    """It is gone with the disc, so the offer to delete it says so."""
    with bench.db() as s:
        s.add(KnownFile(sha256=sha(b"y"), why="exported"))
        s.commit()
    other = {"kind": "other", "sha256": None}
    noise = ("VIDEO_TS/VTS_01_0.IFO", "video_ts/x.bup", "Thumbs.db", "a/.DS_Store", "a/._y.avi")
    disc = bench.disc(
        film("y.avi", b"y"), film("menu.vob", b"m", item=None, sha256=None),
        film("a.dat", b"text", sha256=None, import_error="not_video"),
        ("letter.doc", b"x", other), ("raw/IMG.CR2", b"x", other), ("empty", b"", other),
        *((name, b"x", other) for name in noise),
    )  # fmt: skip
    out = bench.get(disc)
    assert (out["finished"], out["others"]) == (True, 3)
    [listed] = bench.client.get("/api/discs/photos").json()["discs"]
    assert (listed["finished"], listed["others"]) == (True, 3)


def named_face(bench: Bench, photo: Photo) -> tuple[str, str]:
    """A face with a name and one without; their samples."""
    with bench.db() as s:
        person = Person(name="Ada")
        s.add(person)
        s.flush()
        box = {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}
        named = face(s, bench, photo.id, box, person_id=person.id, confirmed=True)
        other = face(s, bench, photo.id, box | {"x": 0.6})
        s.commit()
        return named, other


def test_a_better_read_completes_a_video_in_place(bench: Bench, clip: Clip) -> None:
    good = clip("dvd_ac3.vob").read_bytes()
    bad, row = holes(good, (40_960, 4096), (100_352, 20_480))
    disc = bench.disc(film("a.vob", bad, **row))
    assert counts(bench.get(disc)) == {"new": 1, "partly": 1}
    bench.run(disc)
    [(photo, _)] = rows(bench).values()
    assert photo.original and photo.original.damaged_bytes == 24_576
    assert photo.original.bad == row["bad"]
    named, other = named_face(bench, photo)
    before = poster(bench, photo)
    with bench.db() as s:
        s.get_one(Photo, photo.id).description = "Ada swims"
        done = {"scan": "running", "duration_ms": 6000, "position_ms": 4000, "tries": 1}
        s.execute(update(Video).values(**done))
        s.execute(update(Job).where(Job.kind == "video_scan").values(status="done"))
        s.commit()

    reread(bench, disc, "a.vob", good)
    while bench.turn("disc_hash"):
        pass
    out = bench.finish(disc)["import"]  # nobody asked for it
    assert (out["status"], out["videos_completed"], out["videos_added"]) == ("done", 1, 1)
    [(after, video)] = rows(bench).values()
    assert (after.id, after.description) == (photo.id, "Ada swims")
    o = after.original
    assert o and (o.sha256, o.bad, o.damaged_bytes) == (sha(good), [], 0)
    name = f"video-{sha(good)[:12]}.vob"
    assert files(bench, after) == {name, "preview.jpg"}
    assert (bench.data / str(o.source_path)).read_bytes() == good
    assert (video.scan, video.duration_ms, video.position_ms, video.tries) == (
        "waiting",
        None,
        0,
        0,
    )
    assert bench.jobs("video_scan") == ["done", "queued"]
    with bench.db() as s:
        assert set(s.scalars(select(FaceSample.id))) == {named, other}  # the scan replaces `other`
        assert len(s.scalars(select(PhotoFace)).all()) == 2
    assert before.width == poster(bench, after).width
    assert counts(bench.get(disc)) == {"known": 1}


@pytest.mark.parametrize("found", [2, 3])
def test_a_file_of_a_title_that_turns_up_later(bench: Bench, clip: Clip, found: int) -> None:
    parts = {n: clip(f"title_{n}.vob").read_bytes() for n in (1, 2, 3)}
    there = [n for n in (1, 2, 3) if n != found]
    disc = bench.disc(*title(*(parts[n] for n in there), numbers=(there[0], there[1])))
    bench.run(disc)
    [(photo, _)] = rows(bench).values()
    # a gap is damage; after the last file nobody knows that there was more
    damaged = len(parts[1]) if found == 2 else 0
    assert photo.original and photo.original.damaged_bytes == damaged
    path = f"VIDEO_TS/VTS_01_{found}.VOB"
    with bench.db() as s:
        first = f"VIDEO_TS/VTS_01_{there[0]}.VOB"
        s.execute(update(DiscFile).values(sha256=None))
        s.add(DiscFile(disc_id=disc, **VIDEO, item=first, path=path, size=1, extents=[[0, 1]],
                       bad=[], mtime=MTIME))  # fmt: skip
        s.commit()
    reread(bench, disc, path, parts[found], moved=True)
    while bench.turn("disc_hash"):
        pass
    if found == 3:
        assert counts(bench.run(disc)) == {"known": 1}
        assert len(rows(bench)) == 1 and len(bench.photos()) == 2  # a video of its own
        return
    assert bench.finish(disc)["import"]["videos_completed"] == 1
    [(after, _)] = rows(bench).values()
    assert after.id == photo.id and after.original
    assert after.original.sha256 == sha(parts[1] + parts[2] + parts[3])


def test_a_video_that_was_sent_keeps_its_bytes(bench: Bench, clip: Clip) -> None:
    good = clip("xvid_packed.avi").read_bytes()
    bad, row = holes(good, (90_112, 2048))
    disc = bench.disc(film("a.avi", bad, **row))
    bench.run(disc)
    export(bench, "done", "exported")
    with bench.db() as s:
        s.execute(update(Photo).values(description="Ada swims"))
        s.commit()
    reread(bench, disc, "a.avi", good)
    while bench.turn("disc_hash"):
        pass
    out = bench.finish(disc)
    assert (out["import"]["videos_completed"], counts(out)) == (0, {"new": 1})
    bench.run(disc)
    kept, new = bench.photos()
    assert kept.original and new.original
    assert (kept.original.sha256, new.original.sha256) == (row["sha256"], sha(good))
    assert new.description == "Ada swims"


def test_another_video_at_that_path_is_not_taken_for_it(bench: Bench, clip: Clip) -> None:
    bad, row = holes(clip("xvid_packed.avi").read_bytes(), (90_112, 2048))
    disc = bench.disc(film("a.avi", bad, **row))
    bench.run(disc)
    other = clip("divx3.avi").read_bytes()
    reread(bench, disc, "a.avi", other[: len(bad)] + bytes(max(0, len(bad) - len(other))))
    while bench.turn("disc_hash"):
        pass
    bench.finish(disc)
    assert [p.original.sha256 for p in bench.photos() if p.original] == [row["sha256"]]


def test_dates_places_and_cameras(bench: Bench, clip: Clip) -> None:
    mp4 = clip("h264_aac.mp4")
    exiftool.run(
        "-q", "-overwrite_original", "-QuickTime:CreateDate=2004:08:14 15:22:31",
        "-Keys:Make=Canon", "-Keys:Model=Canon PowerShot S1",
        "-Keys:GPSCoordinates=40.18, 29.06, 0", str(mp4),
    )  # fmt: skip
    avi = bytearray(clip("mjpeg_adpcm.avi").read_bytes())  # as a photo camera writes it
    at = avi.index(b"hdrl") - 4
    [size] = struct.unpack("<I", avi[at : at + 4])
    date = b"IDIT" + struct.pack("<I", 26) + b"Sun Aug 15 10:00:00 2004\n\0"
    avi[at + 4 + size : at + 4 + size] = date
    avi[at : at + 4] = struct.pack("<I", size + len(date))
    avi[4:8] = struct.pack("<I", len(avi) - 8)
    never_set = clip("faces.mp4")
    exiftool.run(
        "-q", "-overwrite_original", "-QuickTime:CreateDate=2000:01:01 00:00:10", str(never_set)
    )
    disc = bench.disc(
        film("a.mp4", mp4.read_bytes()), film("b.avi", bytes(avi)),
        film("c.mp4", never_set.read_bytes()), film("d.vob", clip("dvd_ac3.vob").read_bytes()),
    )  # fmt: skip
    out = bench.run(disc, new_album="Yaz")["import"]
    assert (out["videos_added"], out["held"]) == (4, 1)
    a, b, c, d = (rows(bench)[n][0] for n in ("a.mp4", "b.avi", "c.mp4", "d.vob"))
    assert (a.date_kind, str(a.date_from), a.status) == ("exact", "2004-08-14", "ready")
    assert a.original and a.original.camera == "Canon PowerShot S1"
    assert (a.lat, a.lon) == (40.18, 29.06) and a.place_name
    assert (b.date_kind, str(b.date_from)) == ("exact", "2004-08-15")
    assert c.original and (c.status, c.date_kind, c.original.doubtful) == ("review", "none", True)
    assert c.original.hint_open
    assert (d.status, d.date_kind) == ("ready", "none")
    assert a.album_id == b.album_id == c.album_id == d.album_id != "default"


def test_a_local_time_wins_over_utc(clip: Clip) -> None:
    mp4 = clip("h264_aac.mp4")
    exiftool.run(
        "-q", "-overwrite_original", "-QuickTime:CreateDate=2012:05:03 22:30:00",
        "-Keys:CreationDate=2012:05:04 01:30:00+03:00", str(mp4),
    )  # fmt: skip
    assert originals.read_video_tags(mp4).taken_at == "2012-05-04T01:30:00"
    assert originals.read_video_tags(clip("wmv2.wmv")) == originals.Tags()


def test_a_video_none_of_whose_frames_opens_is_taken(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a grey poster of its shape: what we cannot show may still play elsewhere."""

    def none(*args: Any) -> Any:
        raise video_tools.VideoError("unreadable")

    monkeypatch.setattr(video_tools, "frames", none)
    disc = bench.disc(film("a.wmv", clip("wmv2.wmv").read_bytes()))
    assert bench.run(disc)["import"]["videos_added"] == 1
    [(photo, video)] = rows(bench).values()
    img = poster(bench, photo)
    assert (img.width, img.height, img.deviate()) == (160, 120, 0)
    assert abs(img.avg() - 128) < 2
    assert video.export_as == "original"


def test_disk_full_while_copying(bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch) -> None:
    avi, vob = clip("xvid_packed.avi").read_bytes(), clip("dvd_ac3.vob").read_bytes()
    disc = bench.disc(*plain(1), film("a.avi", avi), film("b.vob", vob))
    real, seen = os.fsync, []

    def full(fd: int) -> None:
        name = os.readlink(f"/proc/self/fd/{fd}")
        if name.endswith(".part") and os.fstat(fd).st_size == len(vob):
            seen.append(name)
            raise OSError(errno.ENOSPC, "full")
        real(fd)

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", full)
        out = bench.run(disc)  # `check` looks for files without a row and the other way round
    assert seen and (out["import"]["status"], out["import"]["error"]) == ("failed", "disk_full")
    assert (out["import"]["added"], out["import"]["videos_added"]) == (1, 1)
    assert (out["import"]["videos_failed"], counts(out)) == (0, {"known": 1, "new": 1})
    assert set(bench.errors(disc).values()) == {None}
    assert bench.jobs("video_scan") == ["queued"]
    assert bench.client.post(f"/api/jobs/{out['import']['job_id']}/retry").status_code == 202
    out = bench.finish(disc)
    assert (out["import"]["status"], out["import"]["videos_added"]) == ("done", 2)


def test_space_is_asked_for_before(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The videos, and twice the largest: to look through it and to export it."""
    sizes = [len(clip(n).read_bytes()) for n in ("xvid_packed.avi", "dvd_ac3.vob")]
    disc = bench.disc(
        film("a.avi", clip("xvid_packed.avi").read_bytes()),
        film("b.vob", clip("dvd_ac3.vob").read_bytes()),
    )
    need = sum(sizes) + 2 * max(sizes) + discs.START_FREE
    monkeypatch.setattr(disc_store, "free", lambda data: need - 1)
    assert detail(bench.post(disc)) == (507, "disk_full")
    monkeypatch.setattr(disc_store, "free", lambda data: need)
    assert bench.post(disc).status_code == 202


def test_deleting_the_disc_keeps_the_video(bench: Bench, clip: Clip) -> None:
    avi = clip("xvid_packed.avi").read_bytes()
    disc = bench.disc(film("a.avi", avi))
    bench.run(disc)
    assert not bench.get(disc)["finished"]  # not before it is exported
    assert bench.client.delete(f"/api/discs/{disc}").status_code == 204
    [(photo, _)] = rows(bench).values()
    assert photo.original and photo.original.disc_id is None
    assert (bench.data / str(photo.original.source_path)).read_bytes() == avi


def test_an_import_waits_for_the_check_of_the_videos(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0.0)
    disc = bench.disc(
        *plain(1), film("a.avi", clip("xvid_packed.avi").read_bytes(), sha256=None),
        film("b.vob", clip("dvd_ac3.vob").read_bytes(), sha256=None),
    )  # fmt: skip
    out = bench.start(disc)
    assert (counts(out), out["import"]["videos_total"]) == ({"unchecked": 2}, 2)
    for _ in range(4):
        assert bench.turn()
    out = bench.get(disc)["import"]
    assert (out["status"], out["added"], out["videos_added"]) == ("running", 1, 0)
    assert bench.turn("disc_hash") and bench.turn("disc_hash")
    assert bench.turn() and set(rows(bench)) == {"a.avi"}  # one is ready: no need to wait
    assert bench.turn("disc_hash")
    out = bench.finish(disc)["import"]
    assert (out["status"], out["videos_total"], out["videos_added"]) == ("done", 2, 2)
    assert bench.jobs("disc_import") == ["done"]  # the end of the check asked for no other one


@pytest.mark.parametrize("restart", [False, True])
def test_a_video_that_kills_the_import_is_left_out(bench: Bench, clip: Clip, restart: bool) -> None:
    disc = bench.disc(
        film("a.avi", clip("xvid_packed.avi").read_bytes()),
        film("b.vob", clip("dvd_ac3.vob").read_bytes()),
    )
    bench.start(disc)
    code = KILLED.replace(
        "owner = originals.Decoder if", "import immascan_api.video_tools as v\nowner = v if"
    ).replace('name == "picture"', 'name == "probe"')
    assert bench.turn()  # it lets the jobs of the photos go first
    done = subprocess.run([sys.executable, "-c", code, "probe", "1"], timeout=60, check=False)
    assert done.returncode == 9
    if restart:
        jobs.requeue_own(bench.engine, "t")
    else:
        with bench.db() as s:
            where = Job.status == "running"
            job_id, owner = s.execute(select(Job.id, Job.owner).where(where)).one()
        jobs._finish(bench.engine, job_id, owner, "worker_crashed")
    out = bench.finish(disc)
    assert (out["import"]["videos_added"], out["import"]["videos_failed"]) == (1, 1)
    assert out["import"]["failed"] == 0
    assert bench.errors(disc) == {"a.avi": "crashed", "b.vob": None}
    assert counts(out) == {"failed": 1, "retry": 1, "known": 1}
    assert detail(bench.post(disc)) == (409, "nothing_to_import")
    assert detail(bench.post(disc, videos=False, retry=True)) == (409, "nothing_to_import")
    out = bench.run(disc, retry=True)
    assert (out["import"]["videos_added"], counts(out)) == (1, {"known": 2})
    assert detail(bench.post(disc, retry=True)) == (409, "nothing_to_import")


def test_a_restart_while_a_video_is_copied_blames_nobody(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = bench.disc(film("a.avi", clip("xvid_packed.avi").read_bytes()))
    bench.start(disc)

    def die(*args: Any) -> None:
        raise Killed

    with monkeypatch.context() as m:
        m.setattr(disc_photos._Import, "copy", die)
        with pytest.raises(Killed):
            while bench.turn():
                pass
    jobs.requeue_own(bench.engine, "t")
    out = bench.finish(disc)["import"]
    assert (out["videos_added"], out["videos_failed"]) == (1, 0)


@pytest.mark.parametrize("where", ["lay_beside", "swap", "_tidy"])
def test_a_kill_during_an_exchange_leaves_one_whole_file(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    good = clip("xvid_packed.avi").read_bytes()
    bad, row = holes(good, (90_112, 2048))
    disc = bench.disc(film("a.avi", bad, **row))
    bench.run(disc)
    reread(bench, disc, "a.avi", good)
    while bench.turn("disc_hash"):
        pass
    owner: Any = disc_photos if where == "_tidy" else disc_photos._Import
    real = getattr(owner, where)

    def die(*args: Any) -> None:
        if where != "_tidy":
            real(*args)
        raise Killed

    with monkeypatch.context() as m:
        m.setattr(owner, where, die)
        with pytest.raises(Killed):
            while bench.turn():
                pass
    jobs.requeue_own(bench.engine, "t")
    with bench.db() as s:  # one of the two is there, whole, whichever the row names
        [o] = [p.original for p in s.scalars(select(Photo))]
        assert o and sha((bench.data / str(o.source_path)).read_bytes()) == o.sha256
    bench.finish(disc)  # nobody has to ask for it again
    [(photo, _)] = rows(bench).values()
    assert files(bench, photo) == {f"video-{sha(good)[:12]}.avi", "preview.jpg"}


def test_faults_that_are_not_the_files(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = bench.disc(film("a.avi", clip("xvid_packed.avi").read_bytes()))

    def fail(e: Exception) -> dict[str, Any]:
        def probe(*args: Any) -> Any:
            raise e

        with monkeypatch.context() as m:
            m.setattr(video_tools, "probe", probe)
            return bench.run(disc, retry=True)

    for code in ("no_memory", "timeout"):
        out = fail(video_tools.VideoError(code))  # type: ignore[arg-type]
        assert (out["import"]["videos_failed"], counts(out)) == (1, {"failed": 1, "retry": 1})
        assert bench.errors(disc) == {"a.avi": "crashed"}
    for e, code in ((JobError("ffmpeg_missing"), "ffmpeg_missing"),
                    (video_tools.VideoError("no_space"), "disk_full")):  # fmt: skip
        out = fail(e)
        assert (out["import"]["status"], out["import"]["error"]) == ("failed", code)
        assert (counts(out), bench.errors(disc)) == ({"new": 1}, {"a.avi": None})
    assert bench.run(disc)["import"]["videos_added"] == 1


def test_an_import_that_the_version_before_began(bench: Bench, clip: Clip) -> None:
    disc = bench.disc(*plain(1), film("a.avi", clip("xvid_packed.avi").read_bytes()))
    bench.start(disc)
    with bench.db() as s:
        d = s.get_one(Disc, disc)
        assert d.import_state
        d.import_state = {k: v for k, v in d.import_state.items() if "video" not in k}
        s.commit()
    assert bench.get(disc)["import"]["videos_total"] == 0
    out = bench.finish(disc)
    assert (out["import"]["added"], out["import"]["videos_added"]) == (1, 0)
    assert bench.run(disc)["import"]["videos_added"] == 1


def test_stop_while_a_video_is_copied(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = bench.disc(film("a.avi", clip("xvid_packed.avi").read_bytes()))
    bench.start(disc)
    real = disc_photos._Import.copy

    def copy(self: Any, image: Any, f: Any) -> Any:
        bench.stop(disc)
        self.looked = 0.0
        return real(self, image, f)

    monkeypatch.setattr(disc_photos._Import, "copy", copy)
    out = bench.finish(disc)
    assert (out["import"]["status"], counts(out), rows(bench)) == ("stopped", {"new": 1}, {})


def test_a_photo_with_the_bytes_of_a_video(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The error of the one says nothing about the other."""
    avi = clip("xvid_packed.avi").read_bytes()
    on_decode(monkeypatch, lambda n: None)
    disc = bench.disc(("a.jpg", avi), film("a.avi", avi))
    out = bench.run(disc)
    assert (out["import"]["failed"], out["import"]["videos_added"]) == (1, 1)
    assert bench.errors(disc) == {"a.jpg": "unreadable", "a.avi": None}


def test_through_the_real_dispatcher(app_client: TestClient, data_dir: Path, clip: Clip) -> None:
    """Import and look through it, in the processes that the app uses."""
    bench = Bench(app_client, data_dir)
    parts = [clip(f"title_{n}.vob").read_bytes() for n in (1, 2, 3)]
    disc = bench.disc(*plain(1), *title(*parts))
    bench.start(disc)
    end = time.monotonic() + 90
    while not (found := rows(bench)) or found["VIDEO_TS/VTS_01_1.VOB"][1].scan != "done":
        assert time.monotonic() < end, (bench.get(disc)["import"], found)
        time.sleep(0.2)
    [(photo, video)] = found.values()
    assert abs((video.duration_ms or 0) - 10_000) < 300
    assert {"preview.jpg", "strip.jpg"} < files(bench, photo)


def test_where_an_earlier_copy_may_be() -> None:
    asked: list[tuple[int, int]] = []

    def places(sizes: list[int], total: int, *there: int) -> Any:
        """The earlier copy has these files; the others are of the same size."""
        at, want = 0, set[tuple[int, int]]()
        for i in there:
            want.add((i, at))
            at += sizes[i]
        asked.clear()

        def same(i: int, at: int) -> bool:
            asked.append((i, at))
            return (i, at) in want

        return video_import.places(sizes, total, same)

    assert places([5, 5, 3], 13, 0, 1, 2) == [(0, 5), (5, 5), (10, 3)]
    assert places([5, 5, 3], 8, 0, 2) == [(0, 5), (10, 3)]
    assert places([5, 5, 5], 10, 0, 2) == [(0, 5), (10, 5)]
    assert places([5, 5], 7) is None
    assert places([5] * 9, 20, 0, 4, 5, 6) == [(0, 5), (20, 5), (25, 5), (30, 5)]
    assert len(asked) == len(set(asked)) == 7  # no GB is read twice
    assert places([5] * 9, 25, 1, 2, 3, 4, 5) is None

    # a hostile title: all zeros, so each file fits anywhere, but the sum never does
    asked.clear()
    sizes = [2**n for n in range(9)]
    assert video_import.places(sizes, 600, lambda i, at: not asked.append((i, at))) is None
    assert len(asked) <= 27
    assert places([5] * 9, 45, *range(9)) is not None


@pytest.mark.parametrize("name", ["../../Evil\n.AVI", ".avi", "avi"])
def test_our_own_extension_in_the_path(tmp_path: Path, clip: Clip, name: str) -> None:
    """For every name that `disc_files` calls a video."""
    assert disc_files.KIND[name.rpartition(".")[2].lower()] == "video"
    raw = tmp_path / "x.raw"
    shutil.copy(clip("xvid_packed.avi"), raw)
    (folder := tmp_path / "f").mkdir()
    made = video_import.make(raw, folder, name, "ab" * 32, True)
    assert made.file == folder / "video-abababababab.avi"


# --- after the review of t05 ---


def forget(bench: Bench, *paths: str) -> None:
    """These videos wait for their hash again, in a job of their own."""
    with bench.db() as s:
        s.execute(update(DiscFile).where(DiscFile.path.in_(paths)).values(sha256=None))
        disc_files.queue_hash(s, s.scalars(select(DiscFile.disc_id)).first() or "")
        s.commit()


def test_a_better_photo_is_not_forgotten_when_another_read_came(bench: Bench, clip: Clip) -> None:
    """The check of the photos ended while another read was wanted; that one left only a video."""
    good = plain(1)[0][1]
    bad, row = holes(good, (len(good) - 40, 8))
    disc = bench.disc(("a.jpg", bad, row), film("a.avi", clip("xvid_packed.avi").read_bytes()))
    bench.run(disc, videos=False)
    reread(bench, disc, "a.jpg", good)
    with bench.db() as s:
        s.get_one(Disc, disc).want = "read"
        s.commit()
    while bench.turn("disc_hash"):
        pass
    assert bench.jobs("disc_import") == ["done"]
    with bench.db() as s:
        s.get_one(Disc, disc).want = None
        s.commit()
    forget(bench, "a.avi")
    assert bench.turn("disc_hash") and bench.jobs("disc_hash")[-1] == "queued"
    assert bench.finish(disc)["import"]["completed"] == 1  # before the hash of the video


@pytest.mark.parametrize("videos", [False, True])
def test_a_better_video_is_not_forgotten_by_an_import_of_photos(
    bench: Bench, clip: Clip, videos: bool
) -> None:
    good = clip("xvid_packed.avi").read_bytes()
    bad, row = holes(good, (90_112, 2048))
    disc = bench.disc(*plain(1), film("a.avi", bad, **row))
    bench.run(disc)
    with bench.db() as s:
        s.execute(update(DiscFile).where(DiscFile.kind == "photo").values(sha256="0" * 64))
        s.commit()
    bench.start(disc, videos=videos)  # and it is open when the check ends
    reread(bench, disc, "a.avi", good)
    while bench.turn("disc_hash"):
        pass
    assert bench.jobs("disc_import") == ["done", "queued"]
    out = bench.finish(disc)["import"]
    assert out["videos_completed"] == 1 and len(rows(bench)) == 1
    assert len(bench.jobs("disc_import")) == (2 if videos else 3)
    assert not bench.turn("disc_hash") and not bench.turn()


def test_photos_are_looked_at_before_the_videos(bench: Bench, clip: Clip) -> None:
    """By a single worker, which takes whatever is first."""
    disc = bench.disc(
        *((*p, {"sha256": None}) for p in plain(2)),
        film("a.avi", clip("xvid_packed.avi").read_bytes(), sha256=None),
        film("b.vob", clip("dvd_ac3.vob").read_bytes(), sha256=None),
    )  # fmt: skip
    bench.start(disc)
    with bench.db() as s:
        s.add(Job(kind="photo_analyse", payload={}, status="failed"))  # `Again` puts others first
        s.commit()
    order, seen = [], []
    while kind := bench.turn(None):
        order.append(kind)
        with bench.db() as s:
            copied = s.scalars(select(Video.photo_id)).all()
            hashed = s.scalars(
                select(DiscFile.id).where(DiscFile.kind == "video", DiscFile.sha256.is_not(None))
            ).all()
            analysed = {p.original.analysed for p in bench.photos() if p.original}
        seen.append((len(hashed), len(copied), analysed))
        if kind == "video_scan":
            break
    at = order.index("photo_analyse")
    assert seen[at] == (0, 0, {analyse.DONE})  # both photos, and no video so far
    assert seen[-1][:2] == (2, 2)
    assert "video_scan" not in order[:-1]


def steps(monkeypatch: pytest.MonkeyPatch, n: int = 50_000) -> None:
    """Every slice ends as soon as it may."""
    monkeypatch.setattr(disc_files, "STEP", n)
    monkeypatch.setattr(disc_files, "BLOCK", 10_000)
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0.0)


def test_a_long_video_gives_the_worker_back(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each slice hashes, copies or proves one step, and none twice."""
    steps(monkeypatch)
    vob = clip("dvd_ac3.vob").read_bytes()
    n = (len(vob) - 1) // 50_000 + 1
    assert n > 3
    read: list[int] = []
    real = disc_files.content

    def content(image: Any, extents: Any, bad: Any, size: int, start: int = 0) -> Any:
        for block in real(image, extents, bad, size, start):
            read.append(len(block))
            yield block

    monkeypatch.setattr(disc_files, "content", content)
    disc = bench.disc(film("a.vob", vob, sha256=None))
    bench.start(disc)
    slices = 0
    while bench.turn("disc_hash"):
        slices += 1
    assert (slices, sum(read)) == (n + 1, len(vob))  # the first one only steps back
    read.clear()
    sizes = []
    while bench.turn():
        sizes += [p.stat().st_size for p in parts(bench, disc)]
    assert sizes == [50_000 * i for i in range(1, n)] + [len(vob)] * (n - 1)
    assert sum(read) == len(vob)
    bench.finish(disc)
    [(photo, _)] = rows(bench).values()
    assert photo.original and (bench.data / str(photo.original.source_path)).read_bytes() == vob
    assert photo.original.sha256 != sha(vob)  # a hash of steps
    assert counts(bench.get(disc)) == {"known": 1}


def parts(bench: Bench, disc: str) -> list[Path]:
    return list(disc_store.folder(bench.data, disc).glob("*.part"))


def hashed(bench: Bench, *films: tuple[str, bytes, dict[str, Any]]) -> str:
    """A disc with these videos, checked, and an import that did nothing yet."""
    disc = bench.disc(*films)
    bench.start(disc)
    while bench.turn("disc_hash"):
        pass
    return disc


def stored(bench: Bench) -> dict[str, bytes]:
    return {
        path: (bench.data / str(p.original.source_path)).read_bytes()
        for path, (p, _) in rows(bench).items()
        if p.original
    }


@pytest.mark.parametrize("dies_at", [3, 11])
def test_a_copy_never_goes_on_in_another_video(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch, dies_at: int
) -> None:
    """`b.vob` is partly copied when `a.vob` gets its hash and goes first; the run dies in that
    copy (once as far as the other one was), and another disc brings `a.vob` meanwhile."""
    steps(monkeypatch)
    a, b = clip("dvd_lpcm16.vob").read_bytes(), clip("dvd_ac3.vob").read_bytes()
    disc = hashed(bench, film("a.vob", a, sha256=None), film("b.vob", b, sha256=None))
    with bench.db() as s:
        first = s.scalar(select(DiscFile.sha256).where(DiscFile.path == "a.vob"))
        s.execute(update(DiscFile).where(DiscFile.path == "a.vob").values(sha256=None))
        s.add(Job(kind="disc_hash", payload={"disc_id": disc}))
        s.commit()
    while not parts(bench, disc):
        assert bench.turn()
    assert bench.turn() and parts(bench, disc)[0].stat().st_size == 100_000
    with bench.db() as s:
        s.execute(update(DiscFile).where(DiscFile.path == "a.vob").values(sha256=first))
        s.execute(update(Job).where(Job.kind == "disc_hash").values(status="done"))
        s.commit()
    real = disc_photos._Import.watch
    calls = []

    def dies(self: Any) -> None:
        calls.append(1)
        if len(calls) == dies_at:
            raise SystemExit
        real(self)

    with monkeypatch.context() as m:
        m.setattr(disc_photos._Import, "watch", dies)
        m.setattr(disc_files, "STEP", 200_000)
        with pytest.raises(SystemExit):
            bench.turn()
    with bench.db() as s:
        s.add(KnownFile(sha256=first, why="exported"))
        s.execute(update(Job).where(Job.status == "running").values(status="queued"))
        s.commit()
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 20.0)
    assert bench.finish(disc)["import"]["videos_added"] == 1
    assert stored(bench) == {"b.vob": b}
    assert parts(bench, disc) == []


def test_a_copy_that_is_not_what_was_written_is_no_import(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The disk lost some of it. The disc still has the video, and is not offered for deletion."""
    steps(monkeypatch)
    vob = clip("dvd_ac3.vob").read_bytes()
    disc = hashed(bench, film("a.vob", vob, sha256=None))
    while not (found := parts(bench, disc)) or found[0].stat().st_size < 100_000:
        assert bench.turn()
    with found[0].open("r+b") as f:
        f.seek(1000)
        f.write(b"x" * 100)
    out = bench.finish(disc)
    assert (out["import"]["videos_failed"], stored(bench), parts(bench, disc)) == (1, {}, [])
    assert (counts(out), out["finished"]) == ({"failed": 1, "retry": 1}, False)
    out = bench.run(disc, retry=True)
    assert out["import"]["videos_added"] == 1 and stored(bench) == {"a.vob": vob}


def test_better_copies_leave_the_result_of_the_import(bench: Bench, clip: Clip) -> None:
    """They come by themselves, right after it: the page still says what the user's import did."""
    vob = clip("dvd_ac3.vob").read_bytes()
    bad, row = holes(vob, (81_920, 2048))
    disc = bench.disc(film("a.vob", bad, **row), film("no.avi", b"x" * 5000))
    first = bench.run(disc)["import"]
    assert (first["videos_added"], first["videos_failed"], first["videos_total"]) == (1, 1, 2)
    bench.stop(disc)
    reread(bench, disc, "a.vob", vob)
    while bench.turn("disc_hash"):
        pass
    out = bench.get(disc)["import"]
    assert (out["status"], out["videos_added"], out["videos_failed"]) == ("running", 1, 1)
    out = bench.finish(disc)["import"]
    same = {"job_id": out["job_id"], "videos_completed": 1, "videos_total": 3}
    assert out == first | same and stored(bench) == {"a.vob": vob}


@pytest.mark.parametrize("how", ["stop", "lost", "short"])
def test_half_a_copy(bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    steps(monkeypatch)
    vob = clip("dvd_ac3.vob").read_bytes()
    disc = hashed(bench, film("a.vob", vob, sha256=None))
    while not (found := parts(bench, disc)):
        assert bench.turn()
    [part] = found
    assert bench.turn() and part.stat().st_size == 100_000
    if how == "stop":
        out = bench.stop(disc)
        assert (out["import"]["status"], part.exists(), counts(out)) == (
            "stopped", False, {"new": 1},
        )  # fmt: skip
        assert bench.run(disc)["import"]["videos_added"] == 1
        return
    if how == "lost":
        part.unlink()
    else:  # shorter than the database says
        os.truncate(part, 60_000)
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 20.0)
    out = bench.finish(disc)
    assert out["import"]["videos_added"] == 1 and not part.exists()
    [(photo, _)] = rows(bench).values()
    assert photo.original and (bench.data / str(photo.original.source_path)).read_bytes() == vob


def test_a_restart_while_a_video_waits_for_its_turn_blames_nobody(
    bench: Bench, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another job can hold the turn for minutes, in low-memory mode."""
    disc = bench.disc(film("a.avi", clip("xvid_packed.avi").read_bytes()))
    bench.start(disc)

    def wait() -> None:
        raise Killed

    with monkeypatch.context() as m:
        m.setattr(lowmem, "turn", wait)
        with pytest.raises(Killed):
            while bench.turn():
                pass
    jobs.requeue_own(bench.engine, "t")
    out = bench.finish(disc)["import"]
    assert (out["videos_added"], out["videos_failed"]) == (1, 0)


def test_a_title_of_nine_files_of_which_four_were_there(bench: Bench, clip: Clip) -> None:
    whole = clip("dvd_ac3.vob").read_bytes()
    size = len(whole) // 9 // 2048 * 2048
    parts = [whole[i * size : (i + 1) * size] for i in range(9)]
    there = (1, 5, 6, 7)
    disc = bench.disc(*title(*(parts[n - 1] for n in there), numbers=there))
    bench.run(disc)
    [(photo, _)] = rows(bench).values()
    better = bench.disc(*title(*parts, numbers=tuple(range(1, 10))))
    with bench.db() as s:  # another read of the same disc found them all
        s.execute(update(PhotoOriginal).values(disc_id=better))
        s.commit()
    assert bench.run(better)["import"]["videos_completed"] == 1
    [(after, _)] = rows(bench).values()
    assert after.id == photo.id and after.original
    assert after.original.sha256 == sha(b"".join(parts))


def test_each_video_once_over_all_discs(bench: Bench, clip: Clip) -> None:
    avi, vob = clip("xvid_packed.avi").read_bytes(), clip("dvd_ac3.vob").read_bytes()
    bench.disc(film("a.avi", avi), film("b.vob", vob))
    two = bench.disc(film("copy.avi", avi), film("x.avi", b"x", import_error="crashed"))
    out = bench.client.get("/api/discs/photos").json()
    assert (out["new"], out["new_videos"]) == (0, 2)
    assert [d["new_videos"] for d in out["discs"]] == [2, 1]
    r = bench.client.post("/api/discs/photos", json={"accept": True})
    assert r.status_code == 202
    while bench.turn():
        pass
    assert bench.client.get("/api/discs/photos").json()["new_videos"] == 0
    assert bench.errors(two)["x.avi"] == "crashed"  # nobody asked for that one
    assert counts(bench.get(two)) == {"known": 1, "failed": 1, "retry": 1}


def test_data_that_may_be_a_film_keeps_the_disc(bench: Bench) -> None:
    raw = b"\0" + b"\xff" * 10 + b"\0" + bytes(range(256)) * 20
    disc = bench.disc(
        film("AVSEQ01.DAT", raw, sha256=None, import_error="unreadable"),
        film("world.dat", raw[1:], sha256=None, import_error="unknown_data"),
        film("a.avi", b"x", item=None, sha256=None, import_error="too_many"),
    )
    out = bench.get(disc)
    assert counts(out) == {"failed": 1, "unknown": 1, "skipped": 1}
    assert detail(bench.post(disc)) == (409, "nothing_to_import")
    with bench.db() as s:
        s.add(KnownFile(sha256=sha(b"y"), why="exported"))
        s.commit()
    done = film("y.avi", b"y")
    assert bench.get(bench.disc(done))["finished"]
    for name, error in (("a.dat", "unknown_data"), ("b.dat", "unreadable"), ("c.avi", "too_many")):
        item = None if error == "too_many" else name
        other = film(name, b"x", item=item, sha256=None, import_error=error)
        assert not bench.get(bench.disc(done, other))["finished"]


def test_a_look_at_a_disc_with_the_most_videos_is_short(bench: Bench) -> None:
    """The page asks for it again and again."""
    disc = bench.disc()
    with bench.db() as s:
        row = {"disc_id": disc, "kind": "video", "size": 1, "extents": [[0, 1]], "bad": []}
        s.execute(insert(DiscFile), [
            row | {"id": f"{i:05}", "path": f"{i}.avi", "item": f"{i}.avi", "sha256": f"{i:064}"}
            for i in range(disc_files.MAX_VIDEOS)
        ])  # fmt: skip
        s.commit()
        start = time.process_time()
        assert len(disc_photos.videos(s, disc)) == disc_files.MAX_VIDEOS
        assert time.process_time() - start < 2


@pytest.mark.parametrize("newer", [False, True])
def test_photos_of_another_read_go_first_too(bench: Bench, clip: Clip, newer: bool) -> None:
    """The check is at its videos when the disc is indexed again; also with a second job for it,
    which must not keep the worker from the first."""
    good = plain(1)[0][1]
    bad, row = holes(good, (len(good) - 40, 8))
    disc = bench.disc(
        ("a.jpg", bad, row), film("a.avi", clip("xvid_packed.avi").read_bytes(), sha256=None)
    )
    bench.run(disc, videos=False)
    with bench.db() as s:
        s.execute(update(Job).values(status="done"))
        disc_files.queue_hash(s, disc)
        s.commit()
    assert bench.turn(None) == "disc_hash"  # it lets others go first from now on
    reread(bench, disc, "a.jpg", good)
    with bench.db() as s:
        # `reread` adds a job, as an index does while the other one runs; else it finds that one
        ours, second = s.scalars(select(Job).where(Job.status == "queued").order_by(Job.id))
        if not newer:
            s.delete(second)
            disc_files.queue_hash(s, disc)
            assert s.get_one(Job, ours.id, populate_existing=True).payload == {"disc_id": disc}
        s.add(Job(kind="photo_ocr", payload={"photo_id": "x"}))
        s.commit()
    order = []
    while (kind := bench.turn(None)) != "photo_ocr":
        order.append(kind)
        assert len(order) < 9, order
    assert order[-1] == "disc_import" and bench.photos()[0].original
    assert bench.photos()[0].original.sha256 == sha(good)
    with bench.db() as s:
        assert s.scalar(select(DiscFile.sha256).where(DiscFile.path == "a.avi")) is None
    for _ in range(9):
        bench.turn("disc_hash")
    assert "queued" not in bench.jobs("disc_hash")


def test_a_disc_waits_for_no_import_that_lets_it_go_first(bench: Bench, clip: Clip) -> None:
    """The first of two discs with the same new photo is at its videos: with one worker the second
    would keep it from ever taking that photo."""
    body = plain(1)[0]
    one = bench.disc(body, film("a.avi", clip("xvid_packed.avi").read_bytes()))
    two = bench.disc(body)
    bench.start(one)
    with bench.db() as s:
        s.execute(update(Job).values(payload={"disc_id": one, "last": True}))
        s.commit()
    bench.start(two)
    for _ in range(9):
        bench.turn(None)
    assert len(bench.photos(one)) == 2 and bench.photos(two) == []
    assert bench.get(two)["import"]["status"] == "done"
