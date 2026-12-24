"""Importing the photos of a read disc (m36). The app's dispatcher claims nothing here: a test runs
the slices itself (`Bench.turn`), so it can stop, kill or change something between two of them."""

import errno
import hashlib
import io
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from immascan_api import (
    analyse,
    cleanup,
    decode,
    disc_files,
    disc_photos,
    disc_store,
    discs,
    jobs,
    metadata,
    originals,
    photo_meta,
)
from immascan_api.db import make_engine
from immascan_api.disc_store import SECTOR
from immascan_api.jobs import JobError
from immascan_api.main import create_app
from immascan_api.models import (
    Album,
    Disc,
    DiscFile,
    Export,
    ExportTarget,
    FaceSample,
    GeoCoord,
    GeoPack,
    Job,
    KnownFile,
    Person,
    Photo,
    PhotoFace,
    PhotoOriginal,
)
from PIL import Image
from sqlalchemy import func, select, true, update
from sqlalchemy.orm import Session

pytestmark = pytest.mark.usefixtures("ripper")
CLAIM = jobs._claim  # the real one: `bench` stubs it
MTIME = "2004-09-01T10:00:00+00:00"
AUGUST = "2004:08:14 15:22:31"


def picture(
    n: int, taken: str | None = None, gps: bool = False, fmt: str = "JPEG", turn: int = 1
) -> bytes:
    """A small picture; each `n` gives other bytes."""
    img = Image.new("RGB", (60, 40), (n * 7 % 256, n * 31 % 256, 90))
    img.putpixel((0, 0), (n % 256, 1, 2))
    exif = Image.Exif()
    if turn != 1:
        exif[0x112] = turn
    if taken:
        exif[0x10F], exif[0x110] = "Canon", "Canon PowerShot A70"
        exif.get_ifd(0x8769)[0x9003] = taken
    if gps:
        exif.get_ifd(0x8825).update({1: "N", 2: (40.0, 10.0, 48.0), 3: "E", 4: (29.0, 3.0, 36.0)})
    out = io.BytesIO()
    img.save(out, fmt, **({"exif": exif} if fmt == "JPEG" else {}))
    return out.getvalue()


def noise(n: int) -> bytes:
    """A JPEG that is mostly picture data."""
    img = Image.effect_noise((160, 120), 40 + n).convert("RGB")
    out = io.BytesIO()
    img.save(out, "JPEG")
    return out.getvalue()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Bench:
    def __init__(self, client: TestClient, data: Path) -> None:
        self.client, self.data = client, data
        self.engine = client.app.state.engine  # type: ignore[attr-defined]

    def db(self) -> Session:
        return Session(self.engine)

    def disc(self, *files: tuple[str, bytes] | tuple[str, bytes, dict[str, Any]], **kw: Any) -> str:
        """A disc that was read, indexed and checked."""
        sectors = sum(len(f[1]) // SECTOR + 1 for f in files) + 1
        with self.db() as s:
            n = s.scalar(select(func.count()).select_from(Disc))
            disc = Disc(**{
                "identity": f"x{n}", "media": "cd", "label": "Yaz 2004",
                "info": {"tracks": [], "encrypted": False}, "sector_bytes": SECTOR,
                "sectors": sectors, "last_read_at": "2026-01-01T00:00:00+00:00",
            } | kw)  # fmt: skip
            s.add(disc)
            s.flush()
            disc_store.prepare(self.data, disc.id, {}, sectors)
            at = 0
            for name, body, *more in files:
                padded = body + bytes(-len(body) % SECTOR)
                if padded:
                    disc_store.write(self.data, disc.id, sectors, at, padded)
                row = {
                    "path": name, "size": len(body), "kind": "photo", "mtime": MTIME, "bad": [],
                    "extents": [[at * SECTOR, len(body)]], "sha256": sha(body),
                } | (more[0] if more else {})  # fmt: skip
                s.add(DiscFile(disc_id=disc.id, **row))
                s.flush()  # ids in this order
                at += len(padded) // SECTOR
            s.commit()
            return disc.id

    def get(self, disc: str) -> dict[str, Any]:
        r = self.client.get(f"/api/discs/{disc}/photos")
        assert r.status_code == 200, r.text
        return dict(r.json())

    def post(self, disc: str, accept: bool = True, **kw: Any) -> Any:
        return self.client.post(f"/api/discs/{disc}/photos", json={"accept": accept, **kw})

    def start(self, disc: str, **kw: Any) -> dict[str, Any]:
        r = self.post(disc, **kw)
        assert r.status_code == 202, r.text
        return dict(r.json())

    def stop(self, disc: str) -> dict[str, Any]:
        r = self.client.post(f"/api/discs/{disc}/photos/stop")
        assert r.status_code == 200, r.text
        return dict(r.json())

    def turn(self, kind: str | None = "disc_import") -> str | None:
        """One job for one slice, with the bookkeeping of the dispatcher: its kind. None: no job
        waits, of this kind or (without one) of any."""
        if (job := CLAIM(self.engine, "t", Job.kind == kind if kind else true())) is None:
            return None
        job_id, kind, payload, owner = job
        try:
            jobs.HANDLERS[kind]({**payload, "_job": [job_id, owner]})
        except jobs.Again:
            jobs._again(self.engine, job_id, owner)
        except Exception as e:
            code = str(e) if isinstance(e, JobError) else f"{type(e).__name__}: {e}"
            jobs._finish(self.engine, job_id, owner, code)
        else:
            jobs._finish(self.engine, job_id, owner, None)
        return kind

    def run(self, disc: str, **kw: Any) -> dict[str, Any]:
        """A whole import; its summary."""
        self.start(disc, **kw)
        return self.finish(disc)

    def finish(self, disc: str) -> dict[str, Any]:
        for _ in range(100):
            if not self.turn():
                self.check(disc)
                return self.get(disc)
        raise AssertionError("never done")

    def check(self, disc: str) -> None:
        """What holds whenever no import runs."""
        with self.db() as s:
            photos = s.scalars(select(Photo)).all()
            for p in photos:
                assert p.original is not None
                master = self.data / p.master_path
                if not p.original.source_path:
                    assert sha(master.read_bytes()) == p.original.sha256
                assert Image.open(master.with_name("preview.jpg")).size
            folders = {f.name for f in self.data.glob("photos/*")}
            assert folders == {p.id for p in photos}
            hashes = [p.original.sha256 for p in photos if p.original]
            assert len(hashes) == len(set(hashes))
        assert not list((disc_store.folder(self.data, disc)).glob("import/*"))
        assert "trying" not in self.errors(disc).values()

    def errors(self, disc: str) -> dict[str, str | None]:
        with self.db() as s:
            rows = s.scalars(select(DiscFile).where(DiscFile.disc_id == disc))
            return {f.path: f.import_error for f in rows}

    def photos(self, disc: str | None = None) -> list[Photo]:
        with self.db() as s:
            stmt = select(Photo).join(PhotoOriginal).order_by(Photo.index, Photo.id)
            if disc:
                stmt = stmt.where(PhotoOriginal.disc_id == disc)
            return list(s.scalars(stmt))

    def albums(self) -> dict[str, str]:
        """The album of each photo, by its path on the disc."""
        with self.db() as s:
            stmt = select(PhotoOriginal.path, Album.name).select_from(Photo)
            return {p: a for p, a in s.execute(stmt.join(PhotoOriginal).join(Album))}

    def names(self, disc: str | None = None) -> list[str]:
        return [p.original.path for p in self.photos(disc) if p.original]

    def jobs(self, kind: str) -> list[str]:
        with self.db() as s:
            return list(s.scalars(select(Job.status).where(Job.kind == kind).order_by(Job.id)))


@pytest.fixture
def bench(app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    monkeypatch.setattr(jobs, "_claim", lambda *a: None)
    return Bench(app_client, data_dir)


def detail(r: Any) -> tuple[int, str]:
    return r.status_code, r.json()["detail"]


def plain(n: int, start: int = 0) -> list[tuple[str, bytes]]:
    return [(f"DCIM/{i}.jpg", picture(i)) for i in range(start, start + n)]


# --- what an import makes ---


def test_accept_takes_date_place_and_album(bench: Bench) -> None:
    with bench.db() as s:
        s.add(GeoPack(id="TR", rows=1))
        s.add(GeoCoord(pack="TR", geonameid=1, name="Bursa", admin1="Bursa", country="Turkey",
                       lat=40.19, lon=29.06, population=9, feature_class="P"))  # fmt: skip
        s.commit()
    disc = bench.disc(
        ("DCIM/a.jpg", picture(1, AUGUST, gps=True)),
        ("DCIM/b.jpg", picture(2, "2004:01:01 00:00:10")),  # a clock that was never set
        ("DCIM/c.jpg", picture(3)),
        ("DCIM/d.jpg", picture(4, "2004:09:20 10:00:00")),  # after the newest file of the disc
    )
    out = bench.start(disc, new_album="Yaz 2004")
    assert (out["new"], out["import"]["status"], out["import"]["total"]) == (4, "running", 4)
    out = bench.finish(disc)["import"]
    assert (out["status"], out["added"], out["held"], out["failed"]) == ("done", 4, 2, 0)
    a, b, c, d = bench.photos()
    assert [p.status for p in (a, b, c, d)] == ["ready", "review", "ready", "review"]
    assert (a.date_kind, a.date_from, a.date_to) == ("exact", "2004-08-14", "2004-08-14")
    assert (a.place_name, round(a.lat or 0, 2), round(a.lon or 0, 2)) == (
        "Bursa, Turkey", 40.18, 29.06,
    )  # fmt: skip
    assert a.original is not None
    assert (a.original.taken_at, a.original.camera) == (
        "2004-08-14T15:22:31", "Canon PowerShot A70",
    )  # fmt: skip
    assert (a.original.doubtful, a.original.hint_open, a.original.file_date) == (
        False, False, "2004-09-01",
    )  # fmt: skip
    for p in (b, c, d):
        assert (p.date_kind, p.place_name) == ("none", None)
    assert [(p.original.doubtful, p.original.hint_open) for p in (b, c, d) if p.original] == [
        (True, True), (False, False), (True, True),
    ]  # fmt: skip
    assert [p.index for p in (a, b, c, d)] == [0, 1, 2, 3]
    assert a.colour == {"enabled": False}
    assert (a.scan_id, a.dust, a.render_path, a.printed_pending) == (None, None, None, False)
    with bench.db() as s:
        assert s.scalars(select(Album.name)).all() == ["Yaz 2004"]
        assert {p.album_id for p in (a, b, c, d)} == set(s.scalars(select(Album.id)))
    assert bench.jobs("photo_analyse") == ["queued"]
    for kind in ("photo_render", "photo_faces", "photo_ocr"):
        assert bench.jobs(kind) == []


def test_review_only_offers_what_the_file_says(bench: Bench) -> None:
    disc = bench.disc(
        ("a.jpg", picture(1, AUGUST, gps=True)),
        ("b.jpg", picture(2)),
        ("found/found_0000001.jpg", picture(3), {"carved": True, "mtime": None}),
    )
    assert bench.run(disc, accept=False)["import"]["held"] == 0
    a, b, c = bench.photos()
    assert {(p.status, p.date_kind, p.place_name) for p in (a, b, c)} == {("review", "none", None)}
    assert [p.original.hint_open for p in (a, b, c) if p.original] == [True, True, False]
    assert c.original is not None and c.original.carved


def test_album_fills_what_the_file_does_not_say(bench: Bench) -> None:
    with bench.db() as s:
        album = Album(name="Tatil", date_kind="year", date_from="2004-01-01", date_to="2004-12-31",
                      presets={"disc_colour": True})  # fmt: skip
        s.add(album)
        s.commit()
        album_id = album.id
    disc = bench.disc(("a.jpg", picture(1, AUGUST)), ("b.jpg", picture(2)))
    assert bench.run(disc, album_id=album_id)["import"]["album_id"] == album_id
    a, b = bench.photos()
    assert (a.date_kind, a.date_from_album) == ("exact", False)
    assert (b.date_kind, b.date_from_album) == ("year", True)
    assert a.colour is None  # the album corrects disc photos: the render decides


def test_place_without_a_pack_and_turned_size(bench: Bench) -> None:
    disc = bench.disc(("a.jpg", picture(1, gps=True, turn=6)))
    bench.run(disc)
    [p] = bench.photos()
    assert p.place_name == "40.18000, 29.06000"
    assert p.original is not None
    assert (p.original.orientation, p.original.width, p.original.height) == (6, 60, 40)
    assert p.rect == {"cx": 20, "cy": 30, "w": 40, "h": 60, "angle": 0}


def test_bmp_becomes_png_and_keeps_its_source(bench: Bench) -> None:
    body = picture(1, fmt="BMP")
    disc = bench.disc(("a.bmp", body))
    bench.run(disc)
    [p] = bench.photos()
    assert p.original is not None and p.original.source_path is not None
    assert p.original.format == "png"
    assert p.master_path == f"photos/{p.id}/original-{sha(body)[:12]}.png"
    assert (bench.data / p.original.source_path).read_bytes() == body


def test_names_of_the_disc_are_never_paths(bench: Bench) -> None:
    bodies = [picture(n) for n in range(4)]
    names = ["../../../evil.jpg", "/etc/evil.jpg", "-execute.jpg", "a\0b\n.jpg"]
    disc = bench.disc(*zip(names, bodies, strict=True))
    assert bench.run(disc)["import"]["added"] == 4
    assert sorted(bench.names()) == sorted(names)
    assert not [f for f in bench.data.parent.rglob("*") if "evil" in f.name]


def test_files_that_cannot_be_opened_cost_only_themselves(bench: Bench) -> None:
    animated = io.BytesIO()
    frames = [Image.new("RGB", (9, 9), c) for c in ("red", "blue")]
    frames[0].save(animated, "GIF", save_all=True, append_images=frames[1:])
    disc = bench.disc(
        ("a.jpg", picture(1)),
        ("b.jpg", b"no picture at all" * 9),
        ("c.gif", animated.getvalue()),
        ("d.jpg", picture(4)),
        ("e.jpg", b"huge", {"sha256": None, "import_error": "too_large"}),  # by the hash job
    )
    out = bench.run(disc)
    assert (out["new"], out["known"], out["failed"]) == (0, 2, 3)
    assert (out["checked"], out["total"]) == (5, 5)
    assert (out["import"]["added"], out["import"]["failed"]) == (2, 2)
    assert bench.errors(disc) == {
        "a.jpg": None, "b.jpg": "unreadable", "c.gif": "animated", "d.jpg": None,
        "e.jpg": "too_large",
    }  # fmt: skip
    assert detail(bench.post(disc)) == (409, "nothing_to_import")
    items = bench.client.get(f"/api/discs/{disc}/files").json()["items"]
    assert [(i["import_error"], i["carved"]) for i in items][1] == ("unreadable", False)


def test_an_odd_error_of_one_file_is_tried_again_later(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = bench.disc(*plain(3))
    seen = []

    def odd(n: int) -> None:
        seen.append(n)
        if len(seen) == 2:
            raise MemoryError

    on_decode(monkeypatch, odd)
    out = bench.run(disc)
    assert (out["import"]["added"], out["import"]["failed"], out["new"]) == (2, 1, 1)
    assert bench.errors(disc)["DCIM/1.jpg"] == "crashed"
    out = bench.run(disc)
    assert (out["import"]["added"], out["known"], out["new"]) == (1, 3, 0)


def test_too_large_for_low_memory_is_tried_again_without_it(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = bench.disc(*plain(2))

    def refuse(self: originals.Decoder, raw: Path, *_: Any) -> None:  # the child has real limits
        decode.check(raw)

    with monkeypatch.context() as low:
        low.setattr(decode, "INTERLACED_LIMIT_LOWMEM", 100)
        low.setattr(originals.Decoder, "picture", refuse)
        low.setenv("IMMASCAN_LOW_MEMORY", "1")
        out = bench.run(disc)
        assert (out["import"]["added"], out["failed"], out["new"]) == (0, 2, 0)
        assert detail(bench.post(disc)) == (409, "nothing_to_import")  # not while the mode is on
        items = bench.client.get(f"/api/discs/{disc}/files").json()["items"]
        assert {i["import_error"] for i in items} == {"too_large"}  # as the web app knows it
    assert bench.get(disc)["new"] == 2
    out = bench.run(disc)
    assert (out["import"]["added"], out["failed"], out["new"]) == (2, 0, 0)
    assert set(bench.errors(disc).values()) == {None}


def on_decode(monkeypatch: pytest.MonkeyPatch, hook: Callable[[int], None]) -> None:
    """`hook` gets the number of the file (from 1) before it is decoded."""
    real, seen = originals.Decoder.picture, []

    def picture(self: originals.Decoder, raw: Path, *args: Any) -> originals.Picture:
        seen.append(raw)
        hook(len(seen))
        return real(self, raw, *args)

    monkeypatch.setattr(originals.Decoder, "picture", picture)


def on_start(monkeypatch: pytest.MonkeyPatch, hook: Callable[[int, int], None]) -> list[int]:
    """`hook` gets the number and the process id of each child that decodes. All ids so far."""
    monkeypatch.setattr(originals, "POLL_SECONDS", 0.05)
    real, pids = originals.Decoder._start, []

    def start(self: originals.Decoder, waiting: Callable[[], None]) -> Any:
        monkeypatch.setattr(originals, "DECODE_SECONDS", 60)
        proc = real(self, waiting)
        pids.append(proc.pid)
        hook(len(pids), proc.pid)
        return proc

    monkeypatch.setattr(originals.Decoder, "_start", start)
    return pids


@pytest.mark.parametrize("how", ["hangs", "killed", "crashes"])
def test_a_child_that_fails_costs_only_the_file_in_hand(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    def harm(n: int, pid: int) -> None:
        if how == "killed" and n < 3:  # it gets a second try
            os.kill(pid, signal.SIGKILL)
        elif how == "crashes" and n == 1:
            os.kill(pid, signal.SIGSEGV)
        elif how == "hangs" and n == 1:
            os.kill(pid, signal.SIGSTOP)
            monkeypatch.setattr(originals, "DECODE_SECONDS", 0.5)

    pids = on_start(monkeypatch, harm)
    disc = bench.disc(*plain(4))
    out = bench.run(disc)["import"]
    assert (out["status"], out["added"], out["failed"]) == ("done", 3, 1)
    why = {"hangs": "too_large", "killed": "crashed", "crashes": "unreadable"}[how]
    assert bench.errors(disc) == {f"DCIM/{n}.jpg": None if n else why for n in range(4)}
    assert not [p for p in pids if Path(f"/proc/{p}").exists()]
    if how == "killed":  # the machine had no memory: the next import has it
        out = bench.run(disc)
        assert (out["import"]["added"], out["import"]["failed"], out["new"]) == (1, 0, 0)


def test_stop_does_not_wait_for_a_file_that_hangs(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = bench.disc(*plain(2))

    def hang(n: int, pid: int) -> None:
        os.kill(pid, signal.SIGSTOP)
        bench.stop(disc)

    pids = on_start(monkeypatch, hang)
    out = bench.run(disc)
    assert (out["import"]["status"], out["import"]["added"], out["new"]) == ("stopped", 0, 2)
    assert set(bench.errors(disc).values()) == {None}
    assert len(pids) == 1 and not Path(f"/proc/{pids[0]}").exists()


# --- each photo once ---


def test_second_disc_adds_only_what_is_new(bench: Bench) -> None:
    shared = plain(3)
    one = bench.disc(*shared, *plain(2, 10))
    two = bench.disc(*[(f"backup/{n}", b) for n, b in shared], *plain(2, 20))
    listed = bench.client.get("/api/discs/photos").json()
    assert ([d["new"] for d in listed["discs"]], listed["new"]) == ([5, 5], 7)
    bench.run(one)
    out = bench.get(two)
    assert (out["new"], out["known"]) == (2, 3)

    with bench.db() as s:  # exported, cleaned up, and the disc deleted
        ids = [p.id for p in bench.photos(one)]
        for p in s.scalars(select(Photo).where(Photo.id.in_(ids))):
            assert p.original is not None
            s.add(KnownFile(sha256=p.original.sha256, why="exported"))
            p.status = "exported"
        s.commit()
        assert bench.get(one)["finished"]
        assert cleanup.clear_photos(s, bench.data, ids) == 5
    assert bench.get(one)["finished"]
    assert bench.client.delete(f"/api/discs/{one}").status_code == 204
    out = bench.run(two)
    assert (out["import"]["added"], out["known"], out["finished"]) == (2, 5, False)


def test_photo_listed_twice_is_imported_once_from_its_best_row(bench: Bench) -> None:
    body = picture(1)
    disc = bench.disc(
        ("found/found_0000009.jpg", body, {"carved": True}),
        ("b/copy.jpg", body),
        ("a/lost.jpg", body, {"bad": [[5, 1]], "damaged_bytes": 1}),
    )
    out = bench.get(disc)
    assert (out["total"], out["new"], out["new_partly"], out["new_carved"]) == (3, 1, 0, 0)
    assert bench.run(disc)["import"]["added"] == 1
    assert bench.names() == ["b/copy.jpg"]


def test_two_discs_at_once_share_out_their_photos(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first disc brings the photo while the second, started before it, decodes it."""
    shared = plain(3)
    one, two = bench.disc(*shared), bench.disc(*shared)
    bench.start(two, new_album="two")

    def slow(n: int) -> None:
        if n == 1:
            bench.start(one, new_album="one")
            assert bench.turn() and not bench.photos(two) and len(bench.photos(one)) == 3

    on_decode(monkeypatch, slow)
    assert bench.turn()
    late = bench.finish(two)["import"]
    assert (late["added"], late["copies"], late["status"]) == (0, 3, "done")
    assert bench.get(one)["import"]["added"] == 3
    assert bench.albums() == dict.fromkeys((n for n, _ in shared), "one")
    bench.check(one)


@pytest.mark.parametrize("how", ["taken", "stopped", "failed", "unusable", "not_wanted"])
def test_a_shared_photo_goes_to_the_first_disc_that_takes_it(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """The imports take turns, a file each; the later disc never takes what the first will."""
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0.0)
    monkeypatch.setattr(disc_photos.time, "sleep", lambda s: pytest.fail("a queued job waits"))
    shared, own = plain(4), plain(1, 20)
    if how == "not_wanted":  # only the later import asks for deleted ones
        with bench.db() as s:
            s.add_all(KnownFile(sha256=sha(b), why="deleted") for _, b in shared)
            s.commit()
    one = bench.disc(("A/1.jpg", picture(9)), ("A/2.jpg", picture(10)), *shared)
    two = bench.disc(*shared, *own)
    bench.start(one, new_album="one")
    bench.start(two, new_album="two", with_deleted=how == "not_wanted")
    assert bench.turn() and bench.turn()
    first = {n: "one" for n, _ in shared}
    if how == "stopped":
        bench.stop(one)
        first = {n: "two" for n, _ in shared}
    elif how == "failed":
        with monkeypatch.context() as m:
            on_decode(m, lambda n: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")))
            assert bench.turn()
        assert bench.get(one)["import"]["status"] == "failed"
        first = {n: "two" for n, _ in shared}
    elif how == "unusable":
        with bench.db() as s:
            s.execute(update(DiscFile).where(
                DiscFile.disc_id == one, DiscFile.path == shared[0][0]
            ).values(import_error="unreadable"))  # fmt: skip
            s.commit()
        first[shared[0][0]] = "two"
    elif how == "not_wanted":
        first = {n: "two" for n, _ in shared}
    out = bench.finish(two)
    assert (out["import"]["status"], out["new"]) == ("done", 0)
    got = bench.albums()
    assert {n: got[n] for n, _ in shared} == first
    assert got[own[0][0]] == "two"
    assert len(got) == len(bench.photos())


def test_a_later_disc_pauses_while_another_worker_imports_the_first(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = plain(1)
    one, two = bench.disc(*shared), bench.disc(*shared)
    bench.start(one)
    slept: list[float] = []
    monkeypatch.setattr(disc_photos.time, "sleep", slept.append)

    def other(n: int) -> None:
        bench.start(two)
        assert bench.turn() and slept == [disc_photos.WAIT_SECONDS]

    on_decode(monkeypatch, other)
    assert bench.turn()
    out = bench.finish(two)
    assert (out["import"]["status"], out["import"]["added"], out["known"]) == ("done", 0, 1)


def test_deleted_photo_is_skipped_unless_asked_for(bench: Bench) -> None:
    files = plain(2)
    disc = bench.disc(*files)
    with bench.db() as s:
        s.add(KnownFile(sha256=sha(files[0][1]), why="deleted"))
        s.commit()
    out = bench.run(disc)
    assert (out["import"]["added"], out["deleted"], out["new"]) == (1, 1, 0)
    assert detail(bench.post(disc)) == (409, "nothing_to_import")
    out = bench.run(disc, with_deleted=True)
    assert (out["import"]["added"], out["deleted"], out["known"]) == (1, 0, 2)
    assert not out["finished"]  # it is here again, and not exported
    assert sorted(p.index for p in bench.photos()) == [0, 1]


# --- slices, stop, kill ---


def test_slices_of_one_file(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0.0)
    disc = bench.disc(*plain(5))
    bench.start(disc)
    for n in range(1, 6):
        assert bench.turn()
        assert len(bench.photos()) == n
        assert set(bench.errors(disc).values()) == {None}
    out = bench.finish(disc)
    assert out["import"]["status"] == "done"
    assert (out["import"]["added"], out["import"]["total"]) == (5, 5)
    assert bench.jobs("disc_import") == ["done"]


def test_stop_keeps_what_is_in_and_a_new_import_adds_the_rest(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = bench.disc(*plain(5))

    def stop(n: int) -> None:
        if n == 2:  # the file in its hands is finished
            assert bench.stop(disc)["import"]["status"] == "stopped"
            assert detail(bench.post(disc)) == (409, "disc_importing")

    on_decode(monkeypatch, stop)
    out = bench.run(disc)
    assert (out["import"]["status"], out["import"]["added"], out["new"]) == ("stopped", 2, 3)
    assert set(bench.errors(disc).values()) == {None}
    assert bench.jobs("photo_analyse") == ["queued"]
    out = bench.run(disc)
    assert (out["import"]["status"], out["import"]["added"], out["known"]) == ("done", 3, 5)
    assert [p.index for p in bench.photos()] == [0, 1, 2, 3, 4]


@pytest.mark.parametrize("stop", [True, False])
def test_reading_tags_one_by_one_ends_at_a_stop_and_with_the_slice(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, stop: bool
) -> None:
    disc = bench.disc(*plain(4))
    bench.start(disc)
    real, calls = originals._exiftool, []

    def broken(paths: list[Path]) -> Any:
        calls.append(len(paths))
        if len(paths) > 1:
            if stop:
                bench.stop(disc)
            else:
                monkeypatch.setattr(jobs, "SLICE_SECONDS", 1000.0)  # the next slices have time
            return None
        return real(paths)

    monkeypatch.setattr(originals, "_exiftool", broken)
    if not stop:
        monkeypatch.setattr(jobs, "SLICE_SECONDS", 0.0)
    assert bench.turn()
    assert calls == [4] and not bench.photos()
    assert set(bench.errors(disc).values()) == {None}
    out = bench.finish(disc)
    assert out["import"]["added"] == (0 if stop else 4)


def test_stop_of_a_waiting_import_ends_it_at_once(bench: Bench) -> None:
    disc = bench.disc(*plain(2))
    bench.start(disc)
    assert bench.stop(disc)["import"]["status"] == "stopped"
    assert bench.jobs("disc_import") == ["done"]
    assert bench.stop(disc)["import"]["status"] == "stopped"  # again: nothing to do
    assert bench.run(disc)["import"]["added"] == 2


KILLED = """
import os, sys
from immascan_api import db, disc_photos, jobs, main, originals
from immascan_api.config import Settings
from immascan_api.models import Job

name, nth = sys.argv[1], int(sys.argv[2])
owner = originals.Decoder if name == "picture" else disc_photos._Import
seen, real = [], getattr(owner, name)


def die(*args):
    seen.append(args)
    if len(seen) == nth:
        os._exit(9)
    return real(*args)


setattr(owner, name, die)
engine = db.make_engine(Settings.from_env().data / "immascan.db")
job_id, kind, payload, owner = jobs._claim(engine, "t", Job.kind == "disc_import")
jobs.HANDLERS[kind]({**payload, "_job": [job_id, owner]})
"""


def killed(bench: Bench, name: str, nth: int, restart: bool) -> None:
    """The process of the import dies in the nth `picture` (decode) or `copy`. Then the dispatcher
    sees a dead worker, or (`restart`) the whole app was gone and starts again."""
    done = subprocess.run([sys.executable, "-c", KILLED, name, str(nth)], timeout=60, check=False)
    assert done.returncode == 9
    if restart:
        jobs.requeue_own(bench.engine, "t")
        return
    with bench.db() as s:
        job_id, owner = s.execute(select(Job.id, Job.owner).where(Job.status == "running")).one()
    jobs._finish(bench.engine, job_id, owner, "worker_crashed")


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("nth", [1, 3])
def test_kill_while_decoding_drops_that_file_only(bench: Bench, nth: int, restart: bool) -> None:
    disc = bench.disc(*plain(5))
    bench.start(disc)
    killed(bench, "picture", nth, restart)
    assert len(bench.photos()) == nth - 1
    assert detail(bench.client.delete(f"/api/discs/{disc}")) == (409, "disc_importing")
    out = bench.finish(disc)
    assert (out["import"]["status"], out["import"]["added"], out["import"]["failed"]) == (
        "done", 4, 1,
    )  # fmt: skip
    assert [n for n, e in bench.errors(disc).items() if e] == [f"DCIM/{nth - 1}.jpg"]
    assert out["new"] == 1  # it can be tried once more
    out = bench.run(disc)
    assert (out["import"]["added"], out["import"]["failed"], out["known"]) == (1, 0, 5)


@pytest.mark.parametrize("restart", [False, True])
def test_kill_before_any_file_is_decoded_blames_none_then_finds_it(
    bench: Bench, restart: bool
) -> None:
    """A whole batch is prepared together: a file that kills there is found one by one."""
    disc = bench.disc(*plain(3))
    bench.start(disc)
    killed(bench, "copy", 2, restart)
    assert bench.photos() == []
    killed(bench, "copy", 2, restart)  # now file by file: the first is in
    out = bench.finish(disc)
    assert (out["import"]["added"], out["import"]["failed"]) == (2, 1)
    assert bench.errors(disc) == {"DCIM/0.jpg": None, "DCIM/1.jpg": "crashed", "DCIM/2.jpg": None}


def test_kill_between_the_files_and_their_row_leaves_no_folder(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = bench.disc(*plain(1))
    bench.start(disc)

    class Killed(BaseException):
        pass

    def die(*a: Any) -> None:
        raise Killed

    with monkeypatch.context() as m:
        m.setattr(disc_photos._Import, "commit", die)
        with pytest.raises(Killed):
            bench.turn()
    assert len(list(bench.data.glob("photos/*"))) == 1
    jobs.requeue_own(bench.engine, "t")
    bench.finish(disc)  # `check`: the folder without a row is gone
    assert bench.run(disc)["import"]["added"] == 1


def test_a_run_that_lost_its_job_keeps_nothing(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its dispatcher was taken for dead and another run does the job."""
    disc = bench.disc(*plain(3))
    bench.start(disc)

    def overtake(n: int) -> None:
        if n == 2:
            jobs.requeue_own(bench.engine, "t")
            assert bench.turn()  # takes the mark for a crash, imports the third

    on_decode(monkeypatch, overtake)
    assert bench.turn()
    out = bench.finish(disc)
    assert (out["import"]["added"], out["import"]["failed"]) == (2, 1)
    assert bench.run(disc)["import"]["added"] == 1


def test_an_old_job_of_the_disc_does_nothing(bench: Bench) -> None:
    disc = bench.disc(*plain(2))
    bench.start(disc)
    with bench.db() as s:
        s.add(Job(kind="disc_import", payload={"disc_id": disc}, status="failed", error="x"))
        s.commit()
        old = s.scalars(select(Job.id).where(Job.status == "failed")).one()
    assert bench.client.post(f"/api/jobs/{old}/retry").status_code == 202
    assert bench.finish(disc)["import"]["added"] == 2
    assert bench.jobs("disc_import") == ["done", "done"]


def test_an_old_job_takes_nothing_of_the_live_one(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = bench.disc(*plain(2))
    bench.start(disc)
    with bench.db() as s:
        s.add(Job(kind="disc_import", payload={"disc_id": disc}, status="failed", error="x"))
        s.commit()
        old = s.scalars(select(Job.id).where(Job.status == "failed")).one()
    real = disc_photos._Import.commit

    def commit(self: Any, *a: Any) -> bool:
        if bench.jobs("disc_import").count("failed"):  # the folder is moved, its row not in yet
            assert bench.client.post(f"/api/jobs/{old}/retry").status_code == 202
            assert bench.turn()
        return real(self, *a)

    monkeypatch.setattr(disc_photos._Import, "commit", commit)
    assert bench.finish(disc)["import"]["added"] == 2


@pytest.mark.parametrize("how", ["stop", "restart"])
def test_a_folder_that_no_run_will_take_up_goes(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    disc = bench.disc(*plain(1))
    bench.start(disc)
    with monkeypatch.context() as m:
        m.setattr(disc_photos._Import, "commit", lambda *a: True)
        m.setattr(disc_photos._Import, "sweep", lambda self: None)
        m.setattr(disc_photos._Import, "end", lambda *a: True)
        assert bench.turn()
    kept = bench.data / "photos" / "of-another"  # not of an import: not its business
    kept.mkdir()
    assert len(list(bench.data.glob("photos/*"))) == 2
    if how == "stop":
        bench.stop(disc)
    else:
        with TestClient(create_app()):
            pass
    assert list(bench.data.glob("photos/*")) == [kept]
    assert not (disc_store.folder(bench.data, disc) / "import").exists()


def test_disk_full_in_the_middle(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    disc = bench.disc(*plain(5))

    def full(n: int) -> None:
        if n == 3:
            raise OSError(errno.ENOSPC, "full")

    with monkeypatch.context() as m:
        on_decode(m, full)
        out = bench.run(disc)
    assert (out["import"]["status"], out["import"]["error"]) == ("failed", "disk_full")
    assert (out["import"]["added"], out["import"]["failed"], out["new"]) == (2, 0, 3)
    assert set(bench.errors(disc).values()) == {None}
    assert bench.jobs("photo_analyse") == ["queued"]
    # from the Jobs page
    assert bench.client.post(f"/api/jobs/{out['import']['job_id']}/retry").status_code == 202
    out = bench.finish(disc)
    assert (out["import"]["status"], out["import"]["added"], out["known"]) == ("done", 5, 5)


def test_low_space_ends_the_import_before_the_disk_is_full(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = bench.disc(*plain(2))
    bench.start(disc)
    monkeypatch.setattr(disc_store, "free", lambda data: discs.CHUNK_FREE)
    assert bench.finish(disc)["import"]["error"] == "disk_full"
    assert bench.photos() == []


# --- routes ---


def test_refusals_of_the_import(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    assert detail(bench.post("nope")) == (404, "disc_not_found")
    assert bench.client.get("/api/discs/nope/photos").status_code == 404
    assert bench.client.post("/api/discs/nope/photos/stop").status_code == 404
    disc = bench.disc(*plain(1))
    assert detail(bench.post(disc, album_id="nope")) == (422, "album_not_found")
    for bad in ({"new_album": " "}, {"new_album": "x" * 81}, {"new_album": "a", "album_id": "b"}):
        assert bench.post(disc, **bad).status_code == 422
    with monkeypatch.context() as m:
        m.setattr(disc_store, "free", lambda data: discs.START_FREE)
        assert detail(bench.post(disc, new_album="Yeni")) == (507, "disk_full")
    for kind in ("disc_index", "disc_hash"):
        with bench.db() as s:
            s.add(Job(kind=kind, payload={"disc_id": disc}))
            if kind == "disc_hash":
                s.execute(update(DiscFile).values(sha256=None))
            s.commit()
        assert detail(bench.post(disc)) == (409, "disc_busy")
        assert bench.get(disc)["checking"]
        with bench.db() as s:
            s.execute(update(Job).values(status="done"))
            s.commit()
    with bench.db() as s:
        s.get_one(Disc, disc).want = "read"
        s.commit()
    assert detail(bench.post(disc)) == (409, "disc_busy")
    with bench.db() as s:
        s.get_one(Disc, disc).want = None
        s.commit()
        assert s.scalars(select(Album)).all() == []  # a refused import makes none
    assert bench.jobs("disc_import") == []
    assert detail(bench.post(bench.disc())) == (409, "nothing_to_import")


def test_disc_is_left_alone_while_it_is_imported(bench: Bench) -> None:
    disc = bench.disc(*plain(1))
    bench.start(disc)
    body = {"agent_id": "a", "drive": "sr0"}
    refused = (409, "disc_importing")
    assert detail(bench.client.post(f"/api/discs/{disc}/read", json=body)) == refused
    assert detail(bench.client.post(f"/api/discs/{disc}/retry", json=body)) == refused
    assert detail(bench.client.delete(f"/api/discs/{disc}")) == refused
    assert detail(bench.post(disc)) == refused
    bench.finish(disc)
    assert bench.client.delete(f"/api/discs/{disc}").status_code == 204
    [p] = bench.photos()
    assert p.original is not None and p.original.disc_id is None
    assert (bench.data / p.master_path).is_file()


def test_import_of_a_disc_that_is_gone_ends_quietly(bench: Bench) -> None:
    disc = bench.disc(*plain(1))
    bench.start(disc)
    with bench.db() as s:
        s.delete(s.get_one(Disc, disc))
        s.commit()
    assert bench.turn()
    assert bench.jobs("disc_import") == ["done"]


def test_import_waits_for_an_index(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(disc_photos, "WAIT_SECONDS", 0.0)
    disc = bench.disc(*plain(1))
    bench.start(disc)
    with bench.db() as s:  # what came after a stop is indexed again
        s.add(Job(kind="disc_index", payload={"disc_id": disc}))
        s.commit()
    assert bench.turn() and not bench.photos()
    assert bench.jobs("disc_import") == ["queued"]
    with bench.db() as s:
        s.execute(update(Job).where(Job.kind == "disc_index").values(status="done"))
        s.commit()
    assert bench.finish(disc)["import"]["added"] == 1


def test_unchecked_files_are_checked_and_imported_in_one_go(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(disc_photos, "WAIT_SECONDS", 0.0)
    a, b = plain(2)
    disc = bench.disc(a, (*b, {"sha256": None}))
    out = bench.get(disc)
    assert (out["checking"], out["checked"], out["total"], out["finished"]) == (False, 1, 2, False)
    out = bench.start(disc)
    assert (out["checking"], out["import"]["total"]) == (True, 2)
    assert bench.turn() and not bench.photos()
    assert bench.turn("disc_hash")
    assert bench.finish(disc)["import"]["added"] == 2


def test_photos_do_not_wait_for_the_videos(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """The photos of a disc are hashed first; its videos can take minutes."""
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0.0)
    monkeypatch.setattr(disc_photos, "WAIT_SECONDS", 0.0)
    photo, unhashed = plain(1)[0], {"sha256": None}
    clip = {"kind": "video", "sha256": None}
    disc = bench.disc(
        (*photo, unhashed), ("a.avi", b"a", clip | {"item": "a.avi"}),
        ("b.avi", b"b", clip | {"item": "b.avi"}),
    )  # fmt: skip
    with bench.db() as s:
        disc_files.queue_hash(s, disc)
        s.commit()
    assert bench.get(disc)["checking"] and detail(bench.post(disc)) == (409, "disc_busy")
    assert bench.turn("disc_hash") and bench.jobs("disc_hash") == ["queued"]
    out = bench.get(disc)
    assert (out["checking"], out["checked"], out["finished"]) == (False, 1, False)
    assert bench.run(disc, videos=False)["import"]["added"] == 1
    assert bench.jobs("disc_hash") == ["queued"]  # one job, and it goes on
    while bench.turn("disc_hash"):
        pass
    with bench.db() as s:
        assert s.scalars(select(DiscFile.id).where(DiscFile.sha256.is_(None))).all() == []


def test_post_checks_videos_again_after_a_cancelled_check(bench: Bench) -> None:
    clip = {"kind": "video", "sha256": None, "item": "a.avi"}
    disc = bench.disc(*plain(1), ("a.avi", b"a", clip))
    assert not bench.get(disc)["checking"]
    assert bench.run(disc, videos=False)["import"]["added"] == 1
    assert bench.jobs("disc_hash") == []
    bench.start(disc)  # no new photo
    assert bench.jobs("disc_hash") == ["queued"]
    while bench.turn("disc_hash"):
        pass
    assert bench.finish(disc)["import"]["videos_failed"] == 1  # it is no video
    assert detail(bench.post(disc)) == (409, "nothing_to_import")
    lost = {"bad": [[0, 1]], "damaged_bytes": 1}
    disc = bench.disc(("a.avi", b"a", clip | lost))
    assert detail(bench.post(disc)) == (409, "nothing_to_import")


def test_import_goes_on_over_an_index_that_replaced_the_rows(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = bench.disc(*plain(3))

    def reindex(n: int) -> None:
        if n == 2:
            with bench.db() as s:
                for f in s.scalars(select(DiscFile)).all():
                    keep = ("path", "size", "mtime", "kind", "extents", "bad", "sha256",
                            "import_error")  # fmt: skip
                    s.add(DiscFile(disc_id=disc, **{k: getattr(f, k) for k in keep}))
                    s.delete(f)
                s.commit()

    on_decode(monkeypatch, reindex)
    assert bench.run(disc)["import"]["added"] == 3


def test_an_album_of_that_name_is_used(bench: Bench) -> None:
    for start in (0, 5):
        bench.run(bench.disc(*plain(1, start)), new_album=" Aile ")
    with bench.db() as s:
        assert s.scalars(select(Album.name)).all() == ["Aile"]
    disc = bench.disc(*plain(1, 9))
    bench.start(disc, new_album="Kisa")
    with bench.db() as s:  # deleted while the import waits
        s.delete(s.scalars(select(Album).where(Album.name == "Kisa")).one())
        s.commit()
    assert bench.finish(disc)["import"]["added"] == 1
    assert bench.photos(disc)[0].album_id is None


def test_all_discs_at_once(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    one = bench.disc(*plain(2))
    two = bench.disc(*plain(2, 1), label=None)
    done = bench.disc(label="Bos")
    busy = bench.disc(*plain(1, 7), want="read")
    r = bench.client.post("/api/discs/photos", json={"accept": True})
    assert r.status_code == 202
    assert r.json() == {
        "started": [one, two],
        "skipped": [
            {"id": done, "code": "nothing_to_import"}, {"id": busy, "code": "disc_busy"},
        ],
    }  # fmt: skip
    while bench.turn():
        pass
    assert len(bench.photos()) == 3
    with bench.db() as s:
        assert sorted(s.scalars(select(Album.name))) == ["Disc 2026-01-01", "Yaz 2004"]
    # room for one disc is no room for two
    big = [bench.disc((f"{n}.jpg", picture(50 + n), {"size": 1 << 30})) for n in range(2)]
    monkeypatch.setattr(disc_store, "free", lambda data: discs.START_FREE + (3 << 29))
    r = bench.client.post("/api/discs/photos", json={"accept": True}).json()
    assert r["started"] == [big[0]]
    assert {"id": big[1], "code": "disk_full"} in r["skipped"]


def test_counts_and_when_a_disc_is_finished(bench: Bench) -> None:
    body = [picture(n) for n in range(6)]
    disc = bench.disc(
        ("a.jpg", body[0]),
        ("b.jpg", body[1], {"bad": [[0, 9]], "damaged_bytes": 9}),
        ("c.jpg", body[2], {"carved": True}),
        ("d.jpg", body[3], {"carved": True, "bad": [[0, 9]], "damaged_bytes": 9}),
        ("lost.jpg", body[4], {"sha256": None, "damaged_bytes": len(body[4])}),
        ("empty.jpg", b"", {"sha256": None}),
        ("e.jpg", body[5], {"import_error": "crashed"}),
    )
    out = bench.get(disc)
    assert {k: out[k] for k in ("checked", "total", "new", "new_partly", "new_carved", "lost")} == {
        "checked": 5, "total": 5, "new": 5, "new_partly": 2, "new_carved": 1, "lost": 1,
    }  # fmt: skip
    assert out["new_bytes"] == sum(len(body[n]) for n in (0, 1, 2, 3, 5))
    assert (out["import"], out["finished"]) == (None, False)

    def finished(*files: Any, **kw: Any) -> bool:
        return bool(bench.get(bench.disc(*files, **kw))["finished"])

    with bench.db() as s:
        s.add_all(KnownFile(sha256=sha(b), why="exported") for b in body[:2])
        s.commit()
    a, b = ("a.jpg", body[0]), ("b.jpg", body[1])
    assert finished(a, b)
    assert finished(a, ("x.jpg", b"x", {"import_error": "unreadable"}))
    assert not finished(a, ("c.jpg", body[2]))
    assert not finished(a, ("x.jpg", body[2], {"import_error": "crashed"}))
    assert not finished(a, ("v.avi", b"v", {"kind": "video", "sha256": None, "item": "v.avi"}))
    assert not finished(a, (*b, {"damaged_bytes": 1}))
    assert not finished(a, (*b, {"sha256": None}))
    assert not finished(a, warnings=["directory_unreadable"])
    assert not finished(a, want="read")
    tracks = [
        {"n": n, "lba": 0, "sectors": 1, "kind": k} for n, k in enumerate(("data", "video_cd"))
    ]
    film = {"tracks": tracks, "encrypted": False}
    assert not finished(a, info=film)  # not taken: only the disc has it
    assert not bench.client.get("/api/discs/photos").json()["discs"][-1]["finished"]
    assert finished(a, info=film | {"films": True})
    assert not finished(("readme", b"x", {"kind": "other", "sha256": None}))


def test_sideways_photos_are_counted_live(bench: Bench) -> None:
    disc = bench.disc(*plain(2))
    assert bench.run(disc)["import"]["sideways"] == 0
    with bench.db() as s:
        s.execute(update(Photo).values(orientation_unsure=True))
        s.commit()
    assert bench.get(disc)["import"]["sideways"] == 2


def test_through_the_real_dispatcher(app_client: TestClient, data_dir: Path) -> None:
    bench = Bench(app_client, data_dir)
    disc = bench.disc(*plain(12))
    bench.start(disc)
    end = time.monotonic() + 60
    while bench.get(disc)["import"]["status"] == "running":
        assert time.monotonic() < end
        time.sleep(0.05)
    bench.check(disc)
    assert bench.get(disc)["import"]["added"] == 12


# --- better bytes for a photo that is here ---


def hurt(body: bytes, at: int = -60, n: int = 40) -> tuple[bytes, dict[str, Any]]:
    """The file with a hole, and what its row says about that."""
    at %= len(body)
    whole = body[:at] + bytes(n) + body[at + n :]
    return whole, {"bad": [[at, n]], "damaged_bytes": n}


class Killed(BaseException):
    pass


def face(s: Session, bench: Bench, photo_id: str, box: dict[str, float], **kw: Any) -> str:
    sample = FaceSample(
        crop_path="", source_photo_id=photo_id, person_id=kw.pop("person_id", None),
        stage=kw.pop("stage", "unknown"),
    )  # fmt: skip
    s.add(sample)
    s.flush()
    sample.crop_path = f"faces/{sample.id}.png"
    (bench.data / "faces").mkdir(exist_ok=True)
    (bench.data / sample.crop_path).write_bytes(b"x")
    s.add(PhotoFace(photo_id=photo_id, box=box, sample_id=sample.id, **kw))
    s.flush()
    return sample.id


def reread(
    bench: Bench, disc: str, path: str, body: bytes, moved: bool = False, **row: Any
) -> None:
    """The disc was read again and more of this file came: its row has no hash yet."""
    image = disc_store.image(bench.data, disc)
    with bench.db() as s:
        where = (DiscFile.disc_id == disc, DiscFile.path == path)
        [[at, _]] = s.scalars(select(DiscFile.extents).where(*where)).one()
    if moved:
        at = image.stat().st_size
    with image.open("r+b") as f:
        f.seek(at)
        f.write(body)
    new = {"extents": [[at, len(body)]], "size": len(body), "sha256": None, "bad": [],
           "damaged_bytes": 0, "import_error": None} | row  # fmt: skip
    with bench.db() as s:
        where = (DiscFile.disc_id == disc, DiscFile.path == path)
        s.execute(update(DiscFile).where(*where).values(**new))
        s.add(Job(kind="disc_hash", payload={"disc_id": disc}))
        s.commit()


def one_file(bench: Bench) -> str:
    """The only photo has a named master of the right bytes, a good preview and no other file."""
    [p] = bench.photos()
    assert p.original is not None
    folder = bench.data / "photos" / p.id
    named = {Path(f).name for f in (p.master_path, p.original.source_path) if f}
    with Image.open(folder / "preview.jpg") as img:
        img.load()
    source = bench.data / (p.original.source_path or p.master_path)
    assert (bench.data / p.master_path).is_file()
    assert sha(source.read_bytes()) == p.original.sha256
    assert {f.name for f in folder.iterdir() if f.is_file()} == named | {"preview.jpg"}
    return p.original.sha256


def export(bench: Bench, status: str = "queued", photo_status: str = "ready") -> None:
    [p] = bench.photos()
    with bench.db() as s:
        target = ExportTarget(kind="folder", name="x", config={})
        s.add(target)
        s.flush()
        s.add(Export(photo_id=p.id, target_id=target.id, status=status))
        s.get_one(Photo, p.id).status = photo_status
        s.commit()


def test_a_better_copy_does_not_wait_for_the_videos(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = picture(1)
    old, row = hurt(body)
    clip = {"kind": "video", "sha256": None}
    disc = bench.disc(
        ("a.jpg", old, row), ("a.avi", b"a", clip | {"item": "a.avi"}),
        ("b.avi", b"b", clip | {"item": "b.avi"}),
    )  # fmt: skip
    bench.run(disc, videos=False)
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0.0)
    reread(bench, disc, "a.jpg", body)
    assert bench.turn("disc_hash")
    assert bench.jobs("disc_hash") == ["queued"]
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 20.0)
    assert bench.finish(disc)["import"]["completed"] == 1
    while bench.turn("disc_hash"):
        pass
    assert bench.get(disc)["import"]["completed"] == 1  # no second import, which finds nothing
    assert bench.jobs("disc_import") == ["done", "done"]


@pytest.mark.parametrize("fmt", ["JPEG", "BMP"])
def test_a_retry_completes_a_photo_in_place(bench: Bench, fmt: str) -> None:
    body = picture(1, fmt=fmt)
    old, row = hurt(body)
    disc = bench.disc(("a.jpg", old, row), *plain(1, 5))
    bench.run(disc, new_album="Yaz")
    before = next(p for p in bench.photos() if p.original and p.original.path == "a.jpg")
    with bench.db() as s:  # the user worked on it
        p = s.get_one(Photo, before.id)
        p.date_kind, p.date_from, p.date_to = "year", "1998-01-01", "1998-12-31"
        p.description, p.place_name, p.rotation, p.status = "Deniz", "Bursa", 90, "ready"
        p.colour, p.render_path = {"enabled": True, "strength": 50}, f"photos/{p.id}/versions/x.jpg"
        p.original.analysed = 2  # type: ignore[union-attr]
        person = Person(name="Someone")
        s.add(person)
        s.flush()
        sample = FaceSample(person_id=person.id, crop_path="faces/x.jpg", source_photo_id=p.id)
        s.add(sample)
        s.flush()
        box = {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}
        s.add(PhotoFace(photo_id=p.id, box=box, sample_id=sample.id, confirmed=True))
        s.execute(update(Job).where(Job.status == "queued").values(status="done"))
        s.commit()
    reread(bench, disc, "a.jpg", body)
    assert bench.turn("disc_hash")  # nobody has to ask for it
    out = bench.finish(disc)
    state = out["import"]
    assert (state["status"], state["completed"], state["added"], state["total"]) == (
        "done", 1, 2, 3,  # on top of what the user's import did
    )  # fmt: skip
    assert (out["new"], out["known"], len(bench.photos())) == (0, 2, 2)
    after = next(p for p in bench.photos() if p.id == before.id)
    assert after.original is not None
    assert (after.original.sha256, after.original.bad, after.original.damaged_bytes) == (
        sha(body), [], 0,
    )  # fmt: skip
    assert (after.date_kind, after.date_from, after.description, after.place_name) == (
        "year", "1998-01-01", "Deniz", "Bursa",
    )  # fmt: skip
    assert (after.rotation, after.status, after.album_id) == (90, "ready", before.album_id)
    assert (after.original.analysed, after.render_path) == (analyse.SEARCHED, None)
    assert after.updated_at > before.updated_at  # part of the image's address in the browser
    assert bench.jobs("photo_render")[-1:] == ["queued"]
    assert bench.jobs("photo_analyse")[-1:] == ["queued"]
    with bench.db() as s:
        assert s.scalars(select(PhotoFace.photo_id)).all() == [before.id]
        s.delete(s.get_one(Photo, next(p.id for p in bench.photos() if p.id != before.id)))
        s.commit()
    assert one_file(bench) == sha(body)


@pytest.mark.parametrize("approved", [False, True])
def test_dust_is_searched_again_unless_the_user_saw_the_mask(bench: Bench, approved: bool) -> None:
    old, row = hurt(picture(1))
    disc = bench.disc(("a.jpg", old, row))
    bench.run(disc)
    [p] = bench.photos()
    with bench.db() as s:
        s.get_one(Photo, p.id).dust = {"enabled": True, "approved": approved, "mask": True}
        s.commit()
    reread(bench, disc, "a.jpg", picture(1))
    assert bench.turn("disc_hash")
    assert bench.finish(disc)["import"]["completed"] == 1
    assert bench.jobs("photo_dust") == ([] if approved else ["queued"])


def test_an_untouched_photo_is_not_rendered(bench: Bench) -> None:
    old, row = hurt(picture(1))
    disc = bench.disc(("a.jpg", old, row))
    bench.run(disc)
    reread(bench, disc, "a.jpg", picture(1))
    assert bench.turn("disc_hash")
    assert bench.finish(disc)["import"]["completed"] == 1
    assert bench.jobs("photo_render") == []


@pytest.mark.parametrize("grown", [True, False])
def test_a_carved_file_changes_its_size(bench: Bench, grown: bool) -> None:
    """Its end was lost, so it ended too early, or ran on into what came after it."""
    body = picture(1)
    if grown:
        old, row = hurt(body[:-20], -20, 20)
    else:
        old, row = hurt(body, -2, 2)
        old += b"other" * 9
    disc = bench.disc(("found/found_0000001.jpg", old, row | {"carved": True}))
    bench.run(disc)
    [p] = bench.photos()
    reread(bench, disc, "found/found_0000001.jpg", body)
    assert bench.turn("disc_hash")
    assert bench.finish(disc)["import"]["completed"] == 1
    assert [q.id for q in bench.photos()] == [p.id]
    assert one_file(bench) == sha(body)


def test_another_file_at_that_path_is_not_taken_for_it(bench: Bench) -> None:
    old, row = hurt(picture(1))
    disc = bench.disc(("a.jpg", old, row), ("b.jpg", *hurt(picture(3))))
    bench.run(disc)
    other = Image.new("RGB", (60, 40), "white")
    out = io.BytesIO()
    other.save(out, "JPEG")
    reread(bench, disc, "a.jpg", out.getvalue())
    assert bench.turn("disc_hash")
    got = bench.finish(disc)
    assert (got["import"]["status"], got["import"]["completed"], got["new"]) == ("done", 0, 1)
    assert sorted(bench.names()) == ["a.jpg", "b.jpg"]
    assert bench.run(disc)["import"]["added"] == 1


@pytest.mark.parametrize("status", ["done", "queued", "failed"])
def test_a_photo_that_is_sent_out_keeps_its_bytes(bench: Bench, status: str) -> None:
    old, row = hurt(picture(1))
    disc = bench.disc(("a.jpg", old, row))
    bench.run(disc, new_album="Yaz")
    [p] = bench.photos()
    with bench.db() as s:
        q = s.get_one(Photo, p.id)
        q.date_kind, q.date_from, q.date_to = "year", "1998-01-01", "1998-12-31"
        q.description, q.place_name, q.lat, q.lon = "Deniz", "Bursa", 40.2, 29.1
        s.commit()
    export(bench, status, "exported" if status == "done" else "ready")
    reread(bench, disc, "a.jpg", picture(1))
    assert bench.turn("disc_hash") and not bench.turn()
    assert one_file(bench) == sha(old)
    assert bench.get(disc)["new"] == 1  # offered as a photo of its own
    out = bench.run(disc)
    assert (out["import"]["added"], out["import"]["completed"]) == (1, 0)
    q = next(x for x in bench.photos() if x.id != p.id)
    assert (q.date_kind, q.date_from, q.description, q.place_name, q.album_id, q.status) == (
        "year", "1998-01-01", "Deniz", "Bursa", p.album_id, "ready",
    )  # fmt: skip


def test_the_better_copy_does_not_bring_back_what_the_user_removed(bench: Bench) -> None:
    body = picture(1, "2004:08:14 15:22:31", gps=True)
    old, row = hurt(body)
    disc = bench.disc(("a.jpg", old, row))
    bench.run(disc)
    [p] = bench.photos()
    with bench.db() as s:
        q = s.get_one(Photo, p.id)
        assert q.place_name and q.date_kind == "exact"  # Accept all
        body_ = photo_meta.PhotoMetaIn.model_validate({"place": None, "date": {"kind": "none"}})
        photo_meta.apply_photo(s, q, body_)
        s.commit()
    export(bench, "done", "exported")
    reread(bench, disc, "a.jpg", body)
    assert bench.turn("disc_hash") and not bench.turn()
    bench.run(disc)
    q = next(x for x in bench.photos() if x.id != p.id)
    assert (q.date_kind, q.place_name, q.lat) == ("none", None, None)
    assert not metadata.keeps_date(q) and not metadata.keeps_place(q)


def test_an_export_that_starts_in_between_keeps_its_bytes(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, row = hurt(picture(1))
    disc = bench.disc(("a.jpg", old, row))
    bench.run(disc)
    reread(bench, disc, "a.jpg", picture(1))
    assert bench.turn("disc_hash")
    on_decode(monkeypatch, lambda n: export(bench) if n == 1 else None)
    out = bench.finish(disc)
    assert (out["import"]["status"], out["import"]["completed"], out["new"]) == ("done", 0, 1)
    assert one_file(bench) == sha(old)


def test_a_damaged_and_a_whole_copy_on_two_discs(bench: Bench) -> None:
    for n, whole_first in enumerate((False, True)):
        body = noise(n)
        old, row = hurt(body)
        damaged = bench.disc((f"x/{n}.jpg", old, row))
        whole = bench.disc((f"backup/{n}.jpg", body))
        first, then = (whole, damaged) if whole_first else (damaged, whole)
        bench.run(first)
        out = bench.run(then)
        assert (out["import"]["added"], out["import"]["completed"], out["import"]["copies"]) == (
            0, int(not whole_first), int(whole_first),
        )  # fmt: skip
        assert (out["new"], bench.get(first)["new"]) == (0, 0)
        assert len(bench.photos()) == n + 1
        assert sha(body) in {p.original.sha256 for p in bench.photos() if p.original}


def test_same_name_and_size_but_another_picture(bench: Bench) -> None:
    body = picture(1, fmt="BMP")
    old, row = hurt(body)
    one = bench.disc(("IMG_1.bmp", old, row))
    two = bench.disc(("IMG_1.bmp", picture(2, fmt="BMP")), ("IMG%1.bmp", body))
    bench.run(one)
    assert bench.run(two)["import"]["added"] == 2
    assert len(bench.photos()) == 3


def test_a_name_and_a_size_are_no_proof(bench: Bench) -> None:
    """Of one picture only what any scan begins with was recovered."""

    def scan(shade: int, fmt: str, **kw: Any) -> bytes:
        img = Image.new("RGB", (320, 240), "white")
        img.paste((shade, 90, 90), (40, 30, 280, 140))
        out = io.BytesIO()
        img.save(out, fmt, **kw)
        return out.getvalue()

    header = {"comment": b"x" * 9000}  # most of the file, and nothing of the picture
    for fmt, kept, kw in (("BMP", 0.3, {}), ("TIFF", 0.1, {}), ("JPEG", 0.9, header)):
        one, two = scan(10, fmt, **kw), scan(200, fmt, **kw)
        size = max(len(one), len(two))
        one, two = one.ljust(size, b"\0"), two.ljust(size, b"\0")
        n = round(size * kept) if fmt != "JPEG" else one.index(b"\xff\xda") + 14
        old, row = hurt(one, n, size - n)
        assert old[:n] == two[:n]
        name = f"Scan1.{fmt.lower()}"
        for first, then in (
            ((name, old, row), (f"b/{name}", two)),
            ((name, two), (f"b/{name}", old, row)),
        ):
            here = len(bench.photos())
            bench.run(bench.disc(first))
            out = bench.run(bench.disc(then))["import"]
            if fmt == "JPEG" and out["failed"] + len(bench.photos()) - here < 2:
                raise AssertionError(out)
            assert (out["completed"], out["copies"]) == (0, 0), fmt
            with bench.db() as s:
                for p in bench.photos():
                    s.delete(s.get_one(Photo, p.id))
                    shutil.rmtree(bench.data / "photos" / p.id)
                s.commit()


def test_a_jpeg_of_which_little_was_recovered_is_no_proof(bench: Bench) -> None:
    body = noise(1)
    old, row = hurt(body, -len(body) * 2 // 3, len(body) // 2 + 9)
    bench.run(bench.disc(("a.jpg", old, row)))
    out = bench.run(bench.disc(("b/a.jpg", body)))["import"]
    assert (out["added"], out["completed"]) == (1, 0)


def test_the_path_leads_to_a_newer_file_after_a_retry(bench: Bench) -> None:
    """The last session of the disc was unreadable at first: the same path is elsewhere now."""
    img = Image.new("RGB", (60, 40), "white")
    out = io.BytesIO()
    img.save(out, "BMP")
    newer = out.getvalue()
    old, row = hurt(newer, 3000, 4000)
    disc = bench.disc(("a.bmp", old, row))
    bench.run(disc)
    reread(bench, disc, "a.bmp", newer, moved=True)
    assert bench.turn("disc_hash")
    got = bench.finish(disc)
    assert (got["import"]["completed"], got["new"]) == (0, 1)
    assert one_file(bench) == sha(old)


def test_a_better_copy_of_a_deleted_file_is_not_called_exported(bench: Bench) -> None:
    body = noise(1)
    old, row = hurt(body)
    bench.run(bench.disc(("a.jpg", old, row)))
    disc = bench.disc(("a.jpg", body))
    with bench.db() as s:
        s.add(KnownFile(sha256=sha(body), why="deleted"))
        s.commit()
    out = bench.run(disc, with_deleted=True)
    assert out["import"]["completed"] == 1
    assert (out["known"], out["finished"]) == (1, False)


@pytest.mark.parametrize("work", ["none", "turned", "face", "deleted face", "mask"])
def test_a_turn_that_was_in_a_hole_is_not_added_to_the_users(bench: Bench, work: str) -> None:
    body = picture(1, turn=6)
    tag = body.index(b"\x12\x01") if b"\x12\x01" in body else body.index(b"\x01\x12")
    old, row = hurt(body, tag, 12)
    disc = bench.disc(("a.jpg", old, row))
    bench.run(disc)
    [p] = bench.photos()
    assert p.original is not None and p.original.orientation == 1
    box = {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}
    with bench.db() as s:
        q = s.get_one(Photo, p.id)
        if work == "turned":
            q.rotation = 90
        elif work == "face":
            face(s, bench, p.id, box, confirmed=True)
        elif work == "deleted face":
            q.rejected_boxes = [box]
        elif work == "mask":
            q.dust = {"enabled": True, "approved": True, "mask": True}
        s.commit()
    reread(bench, disc, "a.jpg", body)
    assert bench.turn("disc_hash")
    out = bench.finish(disc)
    if work == "none":
        assert (out["import"]["completed"], one_file(bench)) == (1, sha(body))
        return
    assert (out["import"]["completed"], out["new"], one_file(bench)) == (0, 1, sha(old))
    out = bench.run(disc)
    assert (out["import"]["added"], len(bench.photos())) == (1, 2)


def test_a_turn_by_the_user_in_between_counts(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = picture(1, turn=6)
    tag = body.index(b"\x12\x01") if b"\x12\x01" in body else body.index(b"\x01\x12")
    old, row = hurt(body, tag, 12)
    disc = bench.disc(("a.jpg", old, row))
    bench.run(disc)

    real = disc_photos._Import.lay_beside

    def turn(self: Any, *args: Any) -> None:
        real(self, *args)
        with bench.db() as s:
            s.execute(update(Photo).values(rotation=90))
            s.commit()

    reread(bench, disc, "a.jpg", body)
    assert bench.turn("disc_hash")
    monkeypatch.setattr(disc_photos._Import, "lay_beside", turn)
    assert bench.finish(disc)["import"]["completed"] == 0
    assert one_file(bench) == sha(old)


@pytest.mark.parametrize(
    "touched",
    [
        None,
        {"confirmed": True},  # drawn or moved
        {"rejected": ["x"]},  # "Not this person"
        {"person_id": "x"},
        {"stage": "childhood"},
    ],
)
def test_faces_are_looked_for_again_only_when_nobody_touched_them(
    bench: Bench, touched: dict[str, Any] | None
) -> None:
    body = picture(1)
    old, row = hurt(body)
    disc = bench.disc(("a.jpg", old, row))
    bench.run(disc)
    [p] = bench.photos()
    box = {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}
    with bench.db() as s:
        s.add(Person(id="x", name="Someone"))
        s.flush()
        there = {face(s, bench, p.id, box), face(s, bench, p.id, box, auto_person_id="x")}
        there |= {face(s, bench, p.id, box, **touched)} if touched else set()
        s.get_one(PhotoOriginal, p.id).analysed = analyse.DONE
        s.commit()
    reread(bench, disc, "a.jpg", body)
    assert bench.turn("disc_hash")
    assert bench.finish(disc)["import"]["completed"] == 1
    with bench.db() as s:
        left = there if touched else set()
        assert set(s.scalars(select(PhotoFace.sample_id))) == left
        assert set(s.scalars(select(FaceSample.id))) == left
        # a search would find the face again where the user moved its box away
        want = analyse.WAITING | (analyse.SEARCHED if touched else 0)
        assert s.get_one(PhotoOriginal, p.id).analysed == want
    assert {f.stem for f in (bench.data / "faces").iterdir()} == left


def renames(monkeypatch: pytest.MonkeyPatch, nth: int) -> None:
    """Dies at the nth file that goes next to the old ones."""
    real, seen = Path.rename, []

    def rename(self: Path, target: Path) -> Path:
        if Path(target).parent.parent.name == "photos":
            seen.append(target)
            if len(seen) == nth:
                raise Killed
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)


def after(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str) -> None:
    real = getattr(owner, name)

    def run(*args: Any, **kw: Any) -> None:
        real(*args, **kw)
        raise Killed

    monkeypatch.setattr(owner, name, run)


def die(*args: Any, **kw: Any) -> None:
    raise Killed


POINTS: dict[str, tuple[bool, Callable[[pytest.MonkeyPatch], None]]] = {
    "marked": (False, lambda m: m.setattr(disc_photos.shutil, "copyfile", die)),
    "old preview copied": (False, lambda m: renames(m, 1)),
    "old preview kept": (False, lambda m: renames(m, 2)),
    "one file laid": (False, lambda m: renames(m, 3)),
    "all laid": (False, lambda m: after(m, disc_photos._Import, "lay_beside")),
    "preview exchanged": (False, lambda m: after(m, disc_photos._Import, "swap")),
    "committed": (True, lambda m: m.setattr(disc_photos, "_tidy", die)),
    "one old file gone": (True, lambda m: after(m, Path, "unlink")),
}


@pytest.mark.parametrize("fmt", ["JPEG", "BMP"])
@pytest.mark.parametrize("point", POINTS)
def test_a_kill_during_an_exchange(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, point: str, fmt: str
) -> None:
    body = picture(1, fmt=fmt)
    old, row = hurt(body)
    disc = bench.disc(("a.jpg", old, row))
    bench.run(disc)
    [p] = bench.photos()
    reread(bench, disc, "a.jpg", body)
    assert bench.turn("disc_hash")
    done, patch = POINTS[point]
    with monkeypatch.context() as m:
        if point == "one old file gone":  # only the last step deletes with this name
            real = disc_photos._tidy_folder
            m.setattr(disc_photos, "_tidy_folder", lambda *a: (patch(m), real(*a)))
        else:
            patch(m)
        with pytest.raises(Killed):
            bench.turn()
    [q] = bench.photos()
    assert q.original is not None and q.id == p.id
    assert q.original.sha256 == sha(body if done else old)
    kept = bench.data / (q.original.source_path or q.master_path)
    assert sha(kept.read_bytes()) == q.original.sha256
    assert (bench.data / q.master_path).is_file()
    with Image.open(bench.data / "photos" / p.id / "preview.jpg") as img:
        img.load()
    jobs.requeue_own(bench.engine, "t")
    out = bench.finish(disc)
    assert out["import"]["completed"] == int(done)
    assert one_file(bench) == q.original.sha256
    if not done:  # it takes the kill for a crash of the file: the next import tries it again
        assert bench.run(disc)["import"]["completed"] == 1
        assert one_file(bench) == sha(body)
    assert [x.id for x in bench.photos()] == [p.id]


@pytest.mark.parametrize("where", ["preview", "beside", "commit"])
def test_disk_full_during_an_exchange(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    old, row = hurt(picture(1))
    disc = bench.disc(("a.jpg", old, row))
    bench.run(disc)
    reread(bench, disc, "a.jpg", picture(1))
    assert bench.turn("disc_hash")

    def full(*args: Any) -> None:
        raise OSError(errno.ENOSPC, "full")

    with monkeypatch.context() as m:
        if where == "preview":
            m.setattr(originals.Decoder, "picture", full)
        elif where == "beside":
            m.setattr(disc_photos.shutil, "copyfile", full)
        else:  # after the exchange of the previews
            real = disc_photos._Import.commit

            def commit(self: Any, *a: Any) -> bool:
                m.setattr(disc_photos._Import, "save", full)
                return real(self, *a)

            m.setattr(disc_photos._Import, "commit", commit)
        out = bench.finish(disc)
    assert (out["import"]["status"], out["import"]["error"]) == ("failed", "disk_full")
    assert one_file(bench) == sha(old)
    assert bench.errors(disc) == {"a.jpg": None}
    assert bench.run(disc)["import"]["completed"] == 1
    assert one_file(bench) == sha(picture(1))


def test_two_discs_complete_the_same_photo(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """The other import clears up the folder while the files of this one lie there."""
    body = noise(1)
    old, row = hurt(body)
    bench.run(bench.disc(("a.jpg", old, row)))
    [p] = bench.photos()
    disc = bench.disc(("b/a.jpg", body))
    real, seen = disc_photos._Import.lay_beside, []

    def lay(self: Any, *a: Any) -> None:
        real(self, *a)
        seen.append(1)
        if len(seen) == 1:
            with bench.db() as s, s.begin():
                disc_photos._tidy(s, bench.data, p.id)
            assert one_file(bench) == sha(old)

    monkeypatch.setattr(disc_photos._Import, "lay_beside", lay)
    assert bench.run(disc)["import"]["completed"] == 1
    assert len(seen) == 2
    assert one_file(bench) == sha(body)


def test_a_photo_that_a_job_reads_waits(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    old, row = hurt(picture(1))
    disc = bench.disc(("a.jpg", old, row))
    bench.run(disc)
    [p] = bench.photos()
    reread(bench, disc, "a.jpg", picture(1))
    assert bench.turn("disc_hash")
    with bench.db() as s:
        s.add(Job(kind="photo_render", payload={"photo_id": p.id}, status="running"))
        s.commit()
    slept: list[float] = []
    monkeypatch.setattr(disc_photos.time, "sleep", slept.append)
    assert bench.turn()
    assert slept == [disc_photos.WAIT_SECONDS]
    assert one_file(bench) == sha(old)
    with bench.db() as s:
        s.execute(update(Job).where(Job.kind == "photo_render").values(status="done"))
        s.commit()
    assert bench.finish(disc)["import"]["completed"] == 1


def test_a_photo_deleted_in_between_comes_back_only_when_asked(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, row = hurt(picture(1))
    disc = bench.disc(("a.jpg", old, row))
    bench.run(disc)
    [p] = bench.photos()
    reread(bench, disc, "a.jpg", picture(1))
    assert bench.turn("disc_hash")

    def gone(n: int) -> None:
        if n == 1:
            assert bench.client.delete(f"/api/photos/{p.id}").status_code == 204

    on_decode(monkeypatch, gone)
    out = bench.finish(disc)
    assert (out["import"]["status"], out["import"]["completed"]) == ("done", 0)
    assert bench.photos() == []


def test_stop_during_the_comparison(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """The files are compared in blocks, and a stop or the end of the slice is seen between two."""
    monkeypatch.setattr(disc_files, "BLOCK", 64)
    old, row = hurt(picture(1))
    disc = bench.disc(("a.jpg", old, row))
    bench.run(disc)
    reread(bench, disc, "a.jpg", picture(1))
    assert bench.turn("disc_hash")
    real = disc_photos._Import.laid_over

    def laid(self: Any, *a: Any) -> Any:
        for n, block in enumerate(real(self, *a)):
            if n == 2:
                bench.stop(disc)
                self.looked = 0.0  # a second later
            assert n < 5
            yield block

    monkeypatch.setattr(disc_photos._Import, "laid_over", laid)
    out = bench.finish(disc)
    assert (out["import"]["status"], out["import"]["completed"]) == ("stopped", 0)
    assert one_file(bench) == sha(old)


# --- discs from before m36 ---


def test_start_queues_the_missing_hash_jobs(bench: Bench) -> None:
    unhashed = {"sha256": None}
    [a, b, c, d] = plain(4)
    old = bench.disc((*a, unhashed), (*b, unhashed))
    bench.disc(c)  # all hashed
    indexed = bench.disc((*d, unhashed))
    bench.disc(("x.jpg", b"x", unhashed | {"import_error": "too_large"}))
    gone = bench.disc((*a, unhashed))
    assert bench.client.delete(f"/api/discs/{gone}").status_code == 204
    with bench.db() as s:
        s.add(Job(kind="disc_index", payload={"disc_id": indexed}))
        s.commit()

    def queued() -> list[str]:
        with bench.db() as s:
            jobs_ = s.scalars(select(Job).where(Job.kind == "disc_hash"))
            return [j.payload["disc_id"] for j in jobs_]

    for _ in range(2):
        engine = make_engine(bench.data / "immascan.db")
        disc_files.queue_missing_hashes(engine)
        engine.dispose()
        assert queued() == [old]
    assert bench.turn("disc_hash")
    disc_files.queue_missing_hashes(bench.engine)
    assert queued() == [old]
    assert bench.get(old)["checked"] == 2


def test_the_app_queues_them_when_it_starts(bench: Bench) -> None:
    disc = bench.disc((*plain(1)[0], {"sha256": None}))
    with TestClient(create_app()):
        assert bench.jobs("disc_hash") == ["queued"]
    assert not bench.get(disc)["finished"]
