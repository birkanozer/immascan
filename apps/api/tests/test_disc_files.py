import hashlib
import io
import json
import os
import re
import shutil
import struct
import threading
import time
import tracemalloc
import zipfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import immascan_api.db
import pytest
from fastapi.testclient import TestClient
from immascan_api import disc_files, disc_store, jobs
from immascan_api.db import make_engine, migrate
from immascan_api.disc_store import SECTOR
from immascan_api.jobs import JobCancelled, JobError
from immascan_api.models import Disc, DiscFile, Job
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from test_schema import from_revision

pytestmark = pytest.mark.usefixtures("ripper")
SECTORS = 100
BYTES = os.urandom(SECTORS * SECTOR)
QUEUE_HASH = disc_files.queue_hash  # the real one: `shelf` stubs it


def entry(path: str, *extents: list[Any], bad: Any = (), **kw: Any) -> dict[str, Any]:
    size = sum(n for _, n in extents)
    return {"path": path, "size": size, "mtime": None, "extents": extents, "bad": bad} | kw


class Shelf:
    """A disc that was read completely, and an indexer that prints what a test gives it."""

    def __init__(self, client: TestClient, data: Path, script: Path) -> None:
        self.client, self.data, self.script = client, data, script
        with self.db() as s:
            disc = Disc(
                identity="x", media="cd", label="Yaz 2006", info={"tracks": [], "encrypted": False},
                sector_bytes=SECTOR, sectors=SECTORS, last_read_at="2026-01-01T00:00:00+00:00",
            )  # fmt: skip
            s.add(disc)
            s.commit()
            self.id = disc.id

    def db(self) -> Session:
        return Session(self.client.app.state.engine)  # type: ignore[attr-defined]

    def read(self) -> None:
        disc_store.prepare(self.data, self.id, {}, SECTORS)
        disc_store.write(self.data, self.id, SECTORS, 0, BYTES)

    def prints(self, text: str, code: int = 0) -> None:
        """The indexer checks its arguments, prints `text` and exits with `code`."""
        out = self.script.with_suffix(".out")
        out.write_text(text)
        self.script.write_text(
            f'#!/bin/sh\n[ "$1" = index ] && [ -f "$2" ] && [ -f "$3" ] && [ -f "$4" ] || exit 9\n'
            f"cat {out}\nexit {code}\n"
        )
        self.script.chmod(0o755)

    def index(self, *files: dict[str, Any]) -> None:
        end = {"end": True, "filesystem": "udf", "warnings": []}
        self.prints("".join(json.dumps(d) + "\n" for d in (*files, end)))
        disc_files.index_job({"disc_id": self.id})

    def get(self, path: str) -> Any:
        return self.client.get(f"/api/discs/{self.id}/{path}")

    def items(self, query: str = "") -> list[dict[str, Any]]:
        return list(self.get(f"files{query}").json()["items"])


@pytest.fixture
def shelf(
    app_client: TestClient, data_dir: Path, ripper: Path, monkeypatch: pytest.MonkeyPatch
) -> Shelf:
    # an index a test runs itself must not leave a hash job for the app's workers to race it with;
    # the workers import their own copy, so an index through the queue still queues one
    monkeypatch.setattr(disc_files, "queue_hash", lambda db, disc_id: None)
    return Shelf(app_client, data_dir, ripper)


def test_index_job_fills_the_table(shelf: Shelf) -> None:
    shelf.read()
    shelf.index(
        entry("Doğum günü/ŞÜKRÜ.JPG", [0, 5000], bad=[[4096, 904]], mtime="2006-07-08T10:00:00Z"),
        entry("VIDEO_TS/VTS_01_1.VOB", [8192, 100], mtime="not a date"),
        entry("readme", [0, 10]),
        entry("empty.txt"),
        entry("gone.txt", [0, 10], bad=[[0, 10]]),
    )
    items = shelf.items()
    assert [(i["path"], i["size"], i["kind"], i["damaged_bytes"]) for i in items] == [
        ("Doğum günü/ŞÜKRÜ.JPG", 5000, "photo", 904),
        ("VIDEO_TS/VTS_01_1.VOB", 100, "video", 0),
        ("readme", 10, "other", 0),
        ("empty.txt", 0, "other", 0),
        ("gone.txt", 10, "other", 10),
    ]
    assert [i["mtime"] for i in items[:2]] == ["2006-07-08T10:00:00+00:00", None]
    out = shelf.client.get(f"/api/discs/{shelf.id}").json()
    assert out["counts"] == {"photo": 1, "video": 1, "other": 3, "damaged": 2, "lost": 1}
    assert [i["path"] for i in shelf.items("?kind=video")] == ["VIDEO_TS/VTS_01_1.VOB"]
    page = shelf.get("files?limit=3").json()
    rest = shelf.get(f"files?limit=3&cursor={page['next_cursor']}").json()
    assert [i["path"] for i in rest["items"]] == ["empty.txt", "gone.txt"]
    assert rest["next_cursor"] is None
    assert not list((shelf.data / "discs" / shelf.id).glob("*.part"))


def test_reindex_replaces(shelf: Shelf) -> None:
    shelf.read()
    shelf.index(entry("a.jpg", [0, 1]), entry("b.jpg", [0, 1]))
    shelf.index(entry("c.jpg", [0, 1]))
    assert [i["path"] for i in shelf.items()] == ["c.jpg"]


def test_job_runs_in_the_dispatcher_and_shows_a_failure(shelf: Shelf) -> None:
    """Through the queue, as `end_read` leaves it; a failed index keeps the earlier list."""

    def run() -> tuple[str | None, str | None]:
        """The job's error and the disc's."""
        with shelf.db() as s:
            job = Job(kind="disc_index", payload={"disc_id": shelf.id})
            s.add(job)
            s.commit()
            end = time.monotonic() + 60
            while (out := shelf.client.get(f"/api/discs/{shelf.id}").json())["indexing"]:
                assert time.monotonic() < end
                time.sleep(0.05)
            s.refresh(job)
            return job.error, out["last_error"]

    shelf.read()
    end = json.loads(END)
    shelf.prints("".join(json.dumps(d) + "\n" for d in (entry("a.jpg", [0, 1]), end)))
    assert run() == (None, None)
    shelf.prints("", code=1)
    assert run() == ("index_failed", "index_failed")
    assert [i["path"] for i in shelf.items()] == ["a.jpg"]
    shelf.prints(END)
    assert run() == (None, None)
    assert shelf.items() == []
    with shelf.db() as s:
        s.get_one(Disc, shelf.id).last_error = "disk_full"
        s.commit()
    shelf.prints("", code=1)
    assert run() == ("index_failed", "disk_full")  # why the read ended matters more


def test_warnings_of_the_index_are_shown_until_the_next_one(shelf: Shelf) -> None:
    def warnings() -> Any:
        return shelf.client.get(f"/api/discs/{shelf.id}").json()["warnings"]

    shelf.read()
    assert warnings() == []
    codes = ["directory_unreadable", "limit_reached", "directory_unreadable"]
    shelf.prints(json.dumps({"end": True, "filesystem": None, "warnings": codes}) + "\n")
    disc_files.index_job({"disc_id": shelf.id})
    assert warnings() == ["directory_unreadable", "limit_reached"]
    shelf.index(entry("a.jpg", [0, 1]))
    assert warnings() == []


def test_index_overtaken_by_a_later_one_changes_nothing(shelf: Shelf) -> None:
    """Two may run at once; the one that started first saw the older map."""
    shelf.read()
    with shelf.db() as s:
        early, late = (
            Job(kind="disc_index", payload={"disc_id": shelf.id}, status="running", owner="t")
            for _ in range(2)
        )
        s.add(early)
        s.flush()
        s.add(late)
        s.commit()
        for job, name in ((late, "new.jpg"), (early, "old.jpg")):
            shelf.prints("".join(json.dumps(d) + "\n" for d in (entry(name), json.loads(END))))
            disc_files.index_job({"disc_id": shelf.id, "_job": [job.id, "t"]})
        s.refresh(early)
        assert early.status == "done"
    assert [i["path"] for i in shelf.items()] == ["new.jpg"]


def test_binary_missing_or_failing_fails_the_job_with_a_code(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    shelf.read()

    def error() -> str:
        with pytest.raises(JobError) as e:
            disc_files.index_job({"disc_id": shelf.id})
        return str(e.value)

    shelf.script.unlink()
    assert error() == "indexer_missing"
    shelf.prints('{"end": true}\n', code=3)
    assert error() == "index_failed"
    shelf.prints("x" * 1000)
    monkeypatch.setattr(disc_files, "MAX_OUTPUT", 999)
    assert error() == "index_invalid"
    shelf.script.write_text("#!/bin/sh\nexec sleep 60\n")
    monkeypatch.setattr(disc_files, "INDEX_SECONDS", 0.2)
    assert error() == "index_failed"


def test_no_process_or_timer_is_left_when_the_output_cannot_be_written(
    shelf: Shelf, tmp_path: Path
) -> None:
    shelf.read()
    started = tmp_path / "started"
    shelf.script.write_text(f"#!/bin/sh\ntouch {started}\n")
    with pytest.raises(FileNotFoundError):
        disc_files.run_indexer(disc_store.folder(shelf.data, shelf.id), tmp_path / "gone" / "x")
    assert not started.exists()
    assert not [t for t in threading.enumerate() if isinstance(t, threading.Timer)]


END = '{"end": true, "filesystem": null, "warnings": []}\n'


@pytest.mark.parametrize(
    "text",
    [
        "",  # nothing at all
        '{"end": true}\n',
        '{"end": true, "warnings": ["Not a code"]}\n',
        '{"end": true, "warnings": [5]}\n',
        '{"end": true, "warnings": [["a"]]}\n',
        json.dumps({"end": True, "warnings": [f"w{n}" for n in range(33)]}) + "\n",
        json.dumps(entry("a", [0, 1])) + "\n",  # no end
        "{\n" + END,
        "[]\n" + END,
        "[" * 100_000 + "\n" + END,
        END + END,
        json.dumps(entry("a", [SECTORS * SECTOR - 1, 2])) + "\n" + END,  # outside the image
        json.dumps(entry("a", [-1, 1])) + "\n" + END,
        json.dumps(entry("a", [0, -1])) + "\n" + END,
        json.dumps(entry("a", [None, -1], [0, 1])) + "\n" + END,
        json.dumps(entry("a", [0.5, 1])) + "\n" + END,
        json.dumps(entry("a", [0, 10], size=5)) + "\n" + END,
        json.dumps(entry("a", [0, 10], size=True)) + "\n" + END,
        json.dumps(entry("a", [0, 10], carved=1)) + "\n" + END,
        json.dumps(entry("a", [0, 10], bad=[[5, 6]])) + "\n" + END,
        json.dumps(entry("a", [0, 10], bad=[[5, 2], [6, 2]])) + "\n" + END,
        json.dumps(entry("", [0, 10])) + "\n" + END,
        json.dumps(entry("a" * 4097, [0, 10])) + "\n" + END,
        '{"path": "a"}\n' + END,
    ],
)
def test_manifest_that_breaks_the_rules_changes_nothing(shelf: Shelf, text: str) -> None:
    shelf.read()
    shelf.index(entry("a.jpg", [0, 1]))
    shelf.prints(text)
    with pytest.raises(JobError, match="index_invalid"):
        disc_files.index_job({"disc_id": shelf.id})
    assert [i["path"] for i in shelf.items()] == ["a.jpg"]


def test_absurd_size_is_cut_to_the_disc_and_odd_names_survive(shelf: Shelf) -> None:
    shelf.read()
    whole = SECTORS * SECTOR
    shelf.index(
        entry("a.vob", [0, 10], size=1 << 60, bad=[[10, (1 << 60) - 10]]),
        entry("half\ud800.jpg", [0, 1]),
    )
    a, half = shelf.items()
    assert (a["size"], a["damaged_bytes"]) == (whole, whole - 10)
    assert half["path"] == "half?.jpg"


def test_films_lie_behind_the_sectors_of_the_disc(shelf: Shelf) -> None:
    shelf.read()
    whole, film = SECTORS * SECTOR, os.urandom(3 * 2324)
    with disc_store.image(shelf.data, shelf.id).open("ab") as f:
        f.write(film)
    extent = [whole, len(film)]
    films = (
        entry("video-cd/track_02.mpg", extent, mtime="2003-01-02T10:00:00Z"),
        # longer than the disc's data, and nothing of it was read
        entry("video-cd/track_03.mpg", size=whole + 2324, bad=[[0, whole + 2324]]),
    )
    end = {"end": True, "filesystem": None, "warnings": ["film_errors"]}
    shelf.prints("".join(json.dumps(d) + "\n" for d in (*films, end)))
    disc_files.index_job({"disc_id": shelf.id})
    a, b = shelf.items()
    assert (a["kind"], a["mtime"], a["damaged_bytes"]) == ("video", "2003-01-02T10:00:00+00:00", 0)
    assert shelf.get(f"files/{a['id']}").content == film
    assert (b["kind"], b["size"], b["damaged_bytes"]) == ("video", whole + 2324, whole + 2324)
    disc = shelf.client.get(f"/api/discs/{shelf.id}").json()
    assert (disc["warnings"], disc["counts"]["lost"]) == (["film_errors"], 1)

    # one byte behind the image: the list stays as it was
    extent[1] += 1
    shelf.prints(json.dumps(entry("a.mpg", extent)) + "\n" + END)
    with pytest.raises(JobError, match="index_invalid"):
        disc_files.index_job({"disc_id": shelf.id})
    assert shelf.items() == [a, b]


def test_index_of_a_deleted_disc_does_nothing(shelf: Shelf) -> None:
    shelf.read()
    shelf.prints(END)
    assert shelf.client.delete(f"/api/discs/{shelf.id}").status_code == 204
    disc_files.index_job({"disc_id": shelf.id})
    with shelf.db() as s:
        assert s.scalars(select(DiscFile)).all() == []


def test_delete_takes_the_file_list_along(shelf: Shelf) -> None:
    shelf.read()
    shelf.index(entry("a.jpg", [0, 1]))
    assert shelf.client.delete(f"/api/discs/{shelf.id}").status_code == 204
    with shelf.db() as s:
        assert s.scalars(select(DiscFile)).all() == []


def test_content_joins_extents_and_zeroes_what_is_bad(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(disc_files, "BLOCK", 7)  # bad ranges across, at and inside block borders
    extents, size = [[50, 20], [0, 0], [10, 13], [5, 3]], 40
    joined = BYTES[50:70] + BYTES[10:23] + BYTES[5:8] + bytes(4)
    for bad in ([], [[0, 1]], [[6, 2], [9, 0], [10, 25]], [[0, 40]], [[3, 4], [7, 7], [39, 1]]):
        want = bytearray(joined)
        for a, n in bad:
            want[a : a + n] = bytes(n)
        got = b"".join(disc_files.content(io.BytesIO(BYTES), extents, bad, size))
        assert got == want, bad
    hole = b"".join(disc_files.content(io.BytesIO(BYTES), [[3, 9], [None, 8], [20, 2]], [], 19))
    assert hole == BYTES[3:12] + bytes(8) + BYTES[20:22]  # what follows a hole does not shift
    short = b"".join(disc_files.content(io.BytesIO(b"abc"), [[1, 5]], [], 5))
    assert short == b"bc\0\0\0"


def test_file_with_a_hole(shelf: Shelf) -> None:
    shelf.read()
    shelf.index(entry("a.bin", [0, 5], [None, 10], [50, 5], bad=[[5, 10]]))
    a = shelf.items()[0]
    assert (a["size"], a["damaged_bytes"]) == (20, 10)
    assert shelf.get(f"files/{a['id']}").content == BYTES[:5] + bytes(10) + BYTES[50:55]


def test_zip_opens_and_bytes_match(shelf: Shelf) -> None:
    shelf.read()
    shelf.index(
        entry("a/ŞÜKRÜ.JPG", [0, 5000], [20000, 5000], bad=[[4096, 2048]], mtime="2006-07-08"),
        entry("b.txt", [100, 50], mtime="1601-01-01T00:00:00"),
        entry("empty"),
    )
    r = shelf.get("files.zip")
    assert r.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert z.testzip() is None
        assert z.namelist() == ["a/ŞÜKRÜ.JPG", "b.txt", "empty", "_damaged.txt"]
        joined = bytearray(BYTES[:5000] + BYTES[20000:25000])
        joined[4096:6144] = bytes(2048)
        assert z.read("a/ŞÜKRÜ.JPG") == joined
        assert z.getinfo("a/ŞÜKRÜ.JPG").date_time == (2006, 7, 8, 0, 0, 0)
        assert z.read("b.txt") == BYTES[100:150]
        assert z.read("empty") == b""
        assert z.read("_damaged.txt").decode() == "a/ŞÜKRÜ.JPG\t2048 of 10000 bytes lost\n"
    with zipfile.ZipFile(io.BytesIO(shelf.get("files.zip?kind=other").content)) as z:
        assert z.namelist() == ["b.txt", "empty"]  # nothing damaged among them


def test_zip_times_are_utc_in_the_extended_timestamp(shelf: Shelf) -> None:
    """The plain time of an entry has no zone and is unpacked as local time."""
    shelf.read()
    shelf.index(
        entry("a", [0, 1], mtime="2006-07-08T10:00:00Z"),
        entry("b", [0, 1], mtime="2006-07-08T13:00:00+03:00"),
        entry("no-date", [0, 1]),
        entry("too-late", [0, 1], mtime="2090-01-01T00:00:00Z"),
    )
    body = shelf.get("files.zip").content
    field = b"UT" + struct.pack("<HBl", 5, 1, 1152352800)
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        assert [z.getinfo(n).extra for n in ("a", "b", "no-date", "too-late")] == (
            [field, field, b"", b""]
        )
        assert z.getinfo("a").date_time == z.getinfo("b").date_time == (2006, 7, 8, 10, 0, 0)
    assert body[31:40] == field  # in the entry's own header too, right after its name


def test_zip_names_are_safe(shelf: Shelf) -> None:
    shelf.read()
    paths = [
        "../../etc/passwd", "/abs", "C:\\x", "a\nb", "same.jpg", "same.jpg", "SAME.jpg",
        "same (2).jpg", "..", "d/.. /e", ".hidden", ".hidden", "x\0y",
    ]  # fmt: skip
    shelf.index(*(entry(p, [0, 1]) for p in paths))
    with zipfile.ZipFile(io.BytesIO(shelf.get("files.zip").content)) as z:
        names = z.namelist()
    assert names == [
        "etc/passwd", "abs", "C_/x", "ab", "same.jpg", "same (2).jpg", "SAME (3).jpg",
        "same (2) (2).jpg", "_", "d/e", ".hidden", ".hidden (2)", "xy",
    ]  # fmt: skip
    assert len({n.casefold() for n in names}) == len(names)


def test_zip_names_work_on_windows() -> None:
    names = disc_files.Names()
    paths = [
        'a<b>:"|?*.jpg', "end. . ", "a.jpg", "A.JPG.", "dir. /CON", "con.txt", "Aux .x", "com1",
        "LPT¹.a", "console.log", "COM10", "...",
    ]  # fmt: skip
    assert [names.unique(disc_files.entry_name(p)) for p in paths] == [
        "a_b______.jpg", "end", "a.jpg", "A (2).JPG", "dir/_CON", "_con.txt", "_Aux .x", "_com1",
        "_LPT¹.a", "console.log", "COM10", "_",
    ]  # fmt: skip


def sparse(tmp_path: Path, size: int) -> tuple[Path, Any]:
    image = tmp_path / "image.bin"
    with image.open("wb") as f:
        f.truncate(size)
    spans = [[0, size]]
    f = SimpleNamespace(
        path="big.vob", size=size, mtime=None, extents=spans, bad=[], damaged_bytes=0
    )
    return image, f


def test_file_larger_than_4_gib_header(tmp_path: Path) -> None:
    image, f = sparse(tmp_path, 5 << 30)
    head = next(disc_files.zip_stream(image, [f]))[:64]
    assert head[:4] == b"PK\3\4"
    assert int.from_bytes(head[4:6], "little") == 45  # needs Zip64
    name = int.from_bytes(head[26:28], "little")
    assert head[30 + name : 32 + name] == b"\1\0"  # the Zip64 field


def test_download_holds_no_file_in_memory(tmp_path: Path) -> None:
    image, f = sparse(tmp_path, 200 << 20)
    tracemalloc.start()
    try:
        total = sum(len(b) for b in disc_files.zip_stream(image, [f]))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert total > 200 << 20
    assert peak < 16 << 20


def test_disc_never_read_gives_409_not_read(shelf: Shelf) -> None:
    for path in ("files.zip", "image", "files/x"):
        r = shelf.get(path)
        assert (r.status_code, r.json()["detail"]) == (409, "not_read")
    assert shelf.items() == []
    r = shelf.client.get("/api/discs/nope/files")
    assert (r.status_code, r.json()["detail"]) == (404, "disc_not_found")


def test_read_that_got_nothing_gives_409_not_read(shelf: Shelf) -> None:
    disc_store.prepare(shelf.data, shelf.id, {}, SECTORS)
    disc_store.mark(shelf.data, shelf.id, SECTORS, [(0, 5, "bad")])
    for path in ("files.zip", "image"):
        assert shelf.get(path).status_code == 409
    disc_store.write(shelf.data, shelf.id, SECTORS, 5, BYTES[:SECTOR])
    for path in ("files.zip", "image"):
        assert shelf.get(path).status_code == 200


def test_image_download(shelf: Shelf) -> None:
    shelf.read()
    r = shelf.get("image")
    assert r.content == BYTES
    assert 'filename="Yaz 2006.iso"' in r.headers["content-disposition"]


def test_image_download_ends_before_the_films(shelf: Shelf) -> None:
    shelf.read()
    with disc_store.image(shelf.data, shelf.id).open("ab") as f:
        f.write(b"film" * 5000)
    r = shelf.get("image")
    assert r.content == BYTES
    assert r.headers["content-length"] == str(len(BYTES))
    assert 'filename="Yaz 2006.iso"' in r.headers["content-disposition"]


def test_content_disposition_is_attachment_and_nosniff(shelf: Shelf) -> None:
    shelf.read()
    shelf.index(entry("x/ŞÜK%RÜ.html", [0, 3000]))
    fid = shelf.items()[0]["id"]
    one = shelf.get(f"files/{fid}")
    assert one.content == BYTES[:3000]
    assert one.headers["content-length"] == "3000"
    assert one.headers["content-disposition"] == (
        "attachment; filename=\"__K_R_.html\"; filename*=UTF-8''%C5%9E%C3%9CK%25R%C3%9C.html"
    )
    assert one.headers["content-type"] == "application/octet-stream"
    for r in (one, shelf.get("files.zip"), shelf.get("image")):
        assert re.match("attachment; ", r.headers["content-disposition"])
        assert r.headers["x-content-type-options"] == "nosniff"
    assert shelf.get("files/nope").json()["detail"] == "file_not_found"


# --- the hash job ---


def hashes(shelf: Shelf) -> list[tuple[str, str | None, str | None]]:
    with shelf.db() as s:
        rows = s.scalars(select(DiscFile).order_by(DiscFile.id))
        return [(f.path, f.sha256, f.import_error) for f in rows]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fail(shelf: Shelf, *paths: str, sha256: str | None = None) -> None:
    """As an import that could not open the files leaves them."""
    with shelf.db() as s:
        for f in s.scalars(select(DiscFile).where(DiscFile.path.in_(paths))):
            if sha256 in (None, f.sha256):
                f.import_error = "unreadable"
        s.commit()


def hash_all(shelf: Shelf) -> int:
    """Runs the job as the queue would, until it is done; how often it gave the worker back."""
    for again in range(100):
        try:
            disc_files.hash_job({"disc_id": shelf.id})
            return again
        except jobs.Again:
            pass
    raise AssertionError("never done")


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The extents of every file read out of the image."""
    seen: list[Any] = []
    real = disc_files.content

    def content(image: Any, extents: Any, bad: Any, size: int, start: int = 0) -> Any:
        seen.append(extents)
        return real(image, extents, bad, size, start)

    monkeypatch.setattr(disc_files, "content", content)
    return seen


def test_reindex_keeps_hashes_until_the_bytes_change(shelf: Shelf, reads: list[Any]) -> None:
    shelf.read()
    a, b = entry("a.jpg", [0, 100]), entry("b.jpg", [100, 100], bad=[[0, 10]])
    shelf.index(a, b)
    hash_all(shelf)
    fail(shelf, "a.jpg", "b.jpg")
    before = [
        ("a.jpg", sha(BYTES[:100]), "unreadable"),
        ("b.jpg", sha(bytes(10) + BYTES[110:200]), "unreadable"),
    ]
    assert hashes(shelf) == before
    reads.clear()
    shelf.index(a, b)
    assert hash_all(shelf) == 0
    assert (hashes(shelf), reads) == (before, [])
    shelf.index(a, entry("b.jpg", [100, 100], bad=[[0, 5]]))
    assert hashes(shelf) == [before[0], ("b.jpg", None, None)]
    hash_all(shelf)
    assert hashes(shelf) == [before[0], ("b.jpg", sha(bytes(5) + BYTES[105:200]), None)]
    assert reads == [[[100, 100]]]


def test_same_name_other_extents_keep_their_own_hashes(shelf: Shelf, reads: list[Any]) -> None:
    shelf.read()
    one, two = entry("a.jpg", [0, 10]), entry("a.jpg", [10, 10])
    shelf.index(one, two)
    hash_all(shelf)
    fail(shelf, "a.jpg", sha256=sha(BYTES[10:20]))
    reads.clear()
    shelf.index(two, one)
    hash_all(shelf)
    assert hashes(shelf) == [
        ("a.jpg", sha(BYTES[10:20]), "unreadable"),
        ("a.jpg", sha(BYTES[:10]), None),
    ]
    assert reads == []


def test_lost_and_empty_files_get_no_hash(shelf: Shelf, reads: list[Any]) -> None:
    shelf.read()
    shelf.index(
        entry("lost.jpg", [0, 10], bad=[[0, 10]]),
        entry("hole.jpg", [None, 10], bad=[[0, 10]]),
        entry("empty.jpg"),
        entry("readme", [0, 10]),
        entry("lost.avi", [0, 10], bad=[[0, 10]]),
        entry("empty.avi"),
        entry("part.jpg", [0, 10], bad=[[0, 9]]),
    )
    hash_all(shelf)
    assert [h[0] for h in hashes(shelf) if h[1]] == ["part.jpg"]
    assert reads == [[[0, 10]]]


def test_hash_job_works_in_slices(
    shelf: Shelf, reads: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0.0)
    shelf.read()
    files = [entry(f"{n}.jpg", [n * 10, 10]) for n in range(3)]
    shelf.index(*files)
    assert hash_all(shelf) == 2
    assert [h[1] for h in hashes(shelf)] == [sha(BYTES[n : n + 10]) for n in (0, 10, 20)]
    assert reads == [[[0, 10]], [[10, 10]], [[20, 10]]]

    shelf.index(*(entry(f"new{n}.jpg", [n * 10, 10]) for n in range(3)))
    reads.clear()
    with pytest.raises(jobs.Again):
        disc_files.hash_job({"disc_id": shelf.id})
    assert shelf.client.delete(f"/api/discs/{shelf.id}").status_code == 204
    disc_files.hash_job({"disc_id": shelf.id})
    assert len(reads) == 1


def test_hash_job_waits_while_the_disc_is_indexed(
    shelf: Shelf, reads: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(disc_files, "INDEX_WAIT", 0.0)
    shelf.read()
    shelf.index(entry("a.jpg", [0, 1]))
    with shelf.db() as s:
        payload = {"disc_id": shelf.id}
        s.add(Job(kind="disc_index", payload=payload, status="running", owner="t"))
        s.commit()
    with pytest.raises(jobs.Again):
        disc_files.hash_job({"disc_id": shelf.id})
    assert reads == []


def test_finished_index_queues_one_hash_job(shelf: Shelf) -> None:
    shelf.read()
    shelf.prints(json.dumps(entry("a.jpg", [0, 100])) + "\n" + END)
    hash_jobs = select(Job).where(Job.kind == "disc_hash")
    with shelf.db() as s:
        s.add(Job(kind="disc_index", payload={"disc_id": shelf.id}))
        s.commit()
        end = time.monotonic() + 60
        while [
            j.status for j in s.scalars(hash_jobs.execution_options(populate_existing=True))
        ] != ["done"]:
            assert time.monotonic() < end
            time.sleep(0.05)
    assert hashes(shelf) == [("a.jpg", sha(BYTES[:100]), None)]
    with shelf.db() as s:
        QUEUE_HASH(s, "other")
        QUEUE_HASH(s, "other")
        assert len(s.scalars(hash_jobs).all()) == 2


def test_carved_files_and_mac_side_files(shelf: Shelf) -> None:
    shelf.read()
    shelf.index(
        entry("found/found_0000001.jpg", [0, 1], carved=True),
        entry("DCIM/._IMG_1.JPG", [0, 1]),
        entry("._IMG_2.jpg", [0, 1]),
        entry("a._b.jpg", [0, 1]),
    )
    with shelf.db() as s:
        rows = s.scalars(select(DiscFile).order_by(DiscFile.id))
        assert [(f.kind, f.carved) for f in rows] == [
            ("photo", True),
            ("other", False),
            ("other", False),
            ("photo", False),
        ]


def test_equal_rows_are_read_once(shelf: Shelf, reads: list[Any]) -> None:
    shelf.read()
    a = entry("a.jpg", [0, 10], bad=[[0, 1]])
    shelf.index(a, a | {"path": "copy.jpg"}, entry("other.jpg", [0, 10]))
    hash_all(shelf)
    want = sha(bytes(1) + BYTES[1:10])
    assert [h[1] for h in hashes(shelf)] == [want, want, sha(BYTES[:10])]
    assert len(reads) == 2
    reads.clear()
    shelf.index(a, a | {"path": "later.jpg"})  # a new row gets the digest that is stored
    hash_all(shelf)
    assert ([h[1] for h in hashes(shelf)], reads) == ([want, want], [])


def test_hashing_stops_at_a_budget_that_nothing_resets(
    shelf: Shelf, reads: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Directory entries may all point at the same bytes: 4 times the image is read, no more."""
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 0.0)
    whole = SECTORS * SECTOR
    shelf.read()
    files = [entry(f"{n}.jpg", [0, whole], bad=[[n, 1]]) for n in range(3)]
    files += [
        entry("half.jpg", [0, whole // 2]),  # 3.5 images so far
        entry("over.jpg", [0, whole], bad=[[3, 1]]),
        entry("fits.jpg", [1, whole // 2]),  # 4
        entry("last.jpg", [0, 1]),
        files[0] | {"path": "copy.jpg"},  # nothing to read
    ]
    shelf.index(*files)
    hash_all(shelf)

    def state() -> list[tuple[str, bool, str | None]]:
        return [(path, digest is not None, error) for path, digest, error in hashes(shelf)]

    done = state()
    assert done == [
        ("0.jpg", True, None),
        ("1.jpg", True, None),
        ("2.jpg", True, None),
        ("half.jpg", True, None),
        ("over.jpg", False, "too_large"),
        ("fits.jpg", True, None),
        ("last.jpg", False, "too_large"),
        ("copy.jpg", True, None),
    ]
    assert len(reads) == 5
    reads.clear()
    shelf.index(*files)
    assert hash_all(shelf) == 0
    assert (state(), reads) == (done, [])


def test_file_over_the_read_limit_is_not_read(
    shelf: Shelf, reads: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(disc_files, "MAX_HASH", 10)
    shelf.read()
    shelf.index(entry("big.jpg", [0, 11]), entry("small.jpg", [0, 10]))
    hash_all(shelf)
    assert hashes(shelf) == [
        ("big.jpg", None, "too_large"),
        ("small.jpg", sha(BYTES[:10]), None),
    ]
    assert reads == [[[0, 10]]]


def on_block(monkeypatch: pytest.MonkeyPatch, hook: Callable[[int], None]) -> None:
    """`hook` gets the file's image offset for every block read of it."""
    real = disc_files.content

    def content(image: Any, extents: Any, bad: Any, size: int, start: int = 0) -> Any:
        for block in real(image, extents, bad, size, start):
            hook(extents[0][0])
            yield block

    monkeypatch.setattr(disc_files, "content", content)
    monkeypatch.setattr(disc_files, "BLOCK", 1000)


def test_file_longer_than_a_slice_is_read_in_one_go(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slice ends inside the second file: it starts again, first of the next slice."""
    clock, seen = [0], []

    def tick(at: int) -> None:  # a block takes a second
        clock[0] += 1
        seen.append(at)

    on_block(monkeypatch, tick)
    monkeypatch.setattr(disc_files, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 3.0)
    shelf.read()
    shelf.index(entry("a.jpg", [0, 2000]), entry("b.jpg", [10000, 5000]))
    hash_all(shelf)
    assert seen == [0, 0, 10000] + [10000] * 5
    assert [h[1] for h in hashes(shelf)] == [sha(BYTES[:2000]), sha(BYTES[10000:15000])]


def test_hash_job_is_cancelled_inside_a_file(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    shelf.read()
    shelf.index(entry("a.jpg", [0, 5000]))
    with shelf.db() as s:
        job = Job(kind="disc_hash", payload={"disc_id": shelf.id}, status="running", owner="t")
        s.add(job)
        s.commit()
        job_id = job.id
    seen: list[int] = []

    def cancel(at: int) -> None:
        if not seen:
            assert shelf.client.post(f"/api/jobs/{job_id}/cancel").status_code == 200
        seen.append(at)

    on_block(monkeypatch, cancel)
    with pytest.raises(JobCancelled):
        disc_files.hash_job({"disc_id": shelf.id, "_job": [job_id, "t"]})
    assert seen == [0]
    assert hashes(shelf) == [("a.jpg", None, None)]


def test_hash_job_stops_inside_a_file_of_a_deleted_disc(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    shelf.read()
    shelf.index(entry("a.jpg", [0, 5000]))
    seen: list[int] = []

    def delete(at: int) -> None:
        if not seen:
            assert shelf.client.delete(f"/api/discs/{shelf.id}").status_code == 204
        seen.append(at)

    on_block(monkeypatch, delete)
    disc_files.hash_job({"disc_id": shelf.id})
    assert seen == [0]


def test_one_hash_job_of_a_disc_works_at_a_time(
    shelf: Shelf, reads: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two that run at once would each spend the whole budget."""
    monkeypatch.setattr(disc_files, "INDEX_WAIT", 0.0)
    shelf.read()
    shelf.index(entry("a.jpg", [0, 1]))
    with shelf.db() as s:
        older, newer = (
            Job(kind="disc_hash", payload={"disc_id": shelf.id}, status="running", owner="t")
            for _ in range(2)
        )
        s.add(older)
        s.flush()
        s.add(newer)
        s.commit()
        first, second = older.id, newer.id
    with pytest.raises(jobs.Again):
        disc_files.hash_job({"disc_id": shelf.id, "_job": [second, "t"]})
    assert reads == []
    disc_files.hash_job({"disc_id": shelf.id, "_job": [first, "t"]})
    assert reads == [[[0, 1]]]


# --- videos: one item, one file or a DVD's title set ---


def test_files_of_a_title_set_are_one_item() -> None:
    dvd = [
        "VIDEO_TS/VIDEO_TS.VOB",
        "VIDEO_TS/VTS_01_0.VOB",
        "VIDEO_TS/VTS_01_3.VOB",  # listed out of order, and there is no _2
        "VIDEO_TS/VTS_01_1.VOB",
        "VIDEO_TS/VTS_02_2.VOB",  # no _1
        "VIDEO_TS/VTS_02_4.VOB",
    ]
    low = ["Yedek/video_ts/video_ts.vob", "Yedek/video_ts/vts_01_1.vob"]
    low += ["Yedek/video_ts/vts_01_2.Vob"]
    loose = [f"mpg/{n}.mpg" for n in range(10)]
    loose += ["AUDIO_TS/VTS_01_1.VOB", "VTS_01_1.VOB", "x/VIDEO_TS.VOB", "VIDEO_TS/film.vob"]
    loose += ["VIDEO_TS/VTS_01_10.VOB", "VIDEO_TS/VTS_1_1.VOB", "VIDEO_TS/VTS_01_1.VOB/a.avi"]
    again = ["VIDEO_TS/vts_01_1.vob"]  # that part is taken
    items = disc_files.video_items([*dvd, *low, *loose, *again])
    one, two, copy = "VIDEO_TS/VTS_01_1.VOB", "VIDEO_TS/VTS_02_2.VOB", "Yedek/video_ts/vts_01_1.vob"
    assert [items[p] for p in dvd] == [None, None, one, one, two, two]
    assert [items[p] for p in low] == [None, copy, copy]
    assert [items[p] for p in (*loose, *again)] == [*loose, *again]


def title(*parts: list[Any], bad: dict[int, Any] | None = None) -> list[dict[str, Any]]:
    return [
        entry(f"VIDEO_TS/VTS_01_{n}.VOB", part, bad=(bad or {}).get(n, []))
        for n, part in enumerate(parts, 1)
    ]


def titles(shelf: Shelf) -> list[list[DiscFile]]:
    with shelf.db() as s:
        files = disc_files.item_rows(s.scalars(select(DiscFile).order_by(DiscFile.id)))
        s.expunge_all()
        return files


def test_item_is_its_files_joined(shelf: Shelf) -> None:
    shelf.read()
    one, two, three = title(
        [0, 100], [500, 50], [200, 100], bad={1: [[90, 10]], 2: [[0, 5], [20, 1]], 3: [[99, 1]]}
    )
    shelf.index(entry("VIDEO_TS/VTS_01_0.VOB", [0, 9]), three, one, entry("a.jpg", [0, 1]), two)
    ((*files,),) = titles(shelf)
    assert [f.path[-5] for f in files] == ["1", "2", "3"]
    want = bytearray(BYTES[:100] + BYTES[500:550] + BYTES[200:300])
    bad = [[90, 10], [100, 5], [120, 1], [249, 1]]
    assert disc_files.item_bad(files) == bad
    for at, n in bad:
        want[at : at + n] = bytes(n)
    with disc_store.image(shelf.data, shelf.id).open("rb") as image:
        assert b"".join(disc_files.item_content(image, files)) == want
    hash_all(shelf)
    assert [h[1] for h in hashes(shelf) if h[1]] == [sha(want), sha(BYTES[:1])]
    assert {path: digest for path, digest, _ in hashes(shelf)}[one["path"]] == sha(want)

    listed = {f["path"]: f for f in shelf.items()}
    first = listed[one["path"]]
    assert first["item"] == listed[two["path"]]["item"] == one["path"]
    assert listed["VIDEO_TS/VTS_01_0.VOB"]["item"] is None and listed["a.jpg"]["item"] is None
    whole = shelf.get(f"files/{first['id']}?item=true")
    assert whole.content == want and whole.headers["content-length"] == "250"
    assert shelf.get(f"files/{first['id']}").content == want[:100]  # still a file of its own
    picture = shelf.get(f"files/{listed['a.jpg']['id']}?item=true")
    assert picture.content == BYTES[:1]


def test_item_is_lost_only_when_all_its_files_are(shelf: Shelf, reads: list[Any]) -> None:
    shelf.read()
    all_ = [[0, 10]]
    shelf.index(*title([0, 10], [10, 10], bad={1: all_, 2: all_}))
    assert [disc_files.item_lost(i) for i in titles(shelf)] == [True]
    hash_all(shelf)
    assert (reads, [h[1:] for h in hashes(shelf)]) == ([], [(None, None)] * 2)
    shelf.index(*title([0, 10], [10, 10], bad={1: all_}))
    assert [disc_files.item_lost(i) for i in titles(shelf)] == [False]
    hash_all(shelf)
    assert hashes(shelf)[0][1] == sha(bytes(10) + BYTES[10:20])


def test_a_missing_file_of_a_title_is_damage(shelf: Shelf) -> None:
    """How much is missing is not known: as much as the largest file, as all but the last are full.
    What comes after the last file cannot be seen."""
    shelf.read()
    one, two, three = title([0, 10], [10, 10], [20, 4], bad={3: [[0, 1]]})
    for files, damaged in (
        ([one, two], 0),
        ([one, two, three], 1),
        ([one, three], 1 + 10),  # no _2
        ([three], 1 + 2 * 4),  # it does not start at _1
        ([entry("clip.avi", [0, 10], bad=[[0, 2]])], 2),
        ([entry("VIDEO_TS/film.vob", [0, 10])], 0),
    ):
        shelf.index(*files)
        [item] = titles(shelf)
        assert disc_files.item_damaged(item) == damaged
        assert not disc_files.item_lost(item)
        with disc_store.image(shelf.data, shelf.id).open("rb") as image:
            joined = b"".join(disc_files.item_content(image, item))
        assert len(joined) == sum(f["size"] for f in files)


def test_photos_are_reported_done_once_before_the_videos(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    shelf.read()
    clips = [entry(f"{n}.avi", [n, 1]) for n in range(3)]
    done: list[int] = []

    def photos_done() -> None:
        done.append(sum(digest is not None for _, digest, _ in hashes(shelf)))

    def run() -> list[int]:
        done.clear()
        payload = {"disc_id": shelf.id}
        for _ in range(100):
            try:
                disc_files.hash_job(payload, photos_done)
                return done
            except jobs.Again:
                pass
        raise AssertionError("never done")

    for seconds in (20.0, 0.0):  # in one slice; in a slice for every file
        monkeypatch.setattr(jobs, "SLICE_SECONDS", seconds)
        shelf.index(entry("a.jpg", [50, 1]), entry("b.jpg", [60, 2]), *clips)
        assert run() == [2]
        assert run() == []  # nothing waits any more
        shelf.index()
    shelf.index(*clips)
    assert run() == [0]  # a run before this one may have had no chance to say it


def test_reindex_keeps_the_hashes_of_unchanged_items(shelf: Shelf, reads: list[Any]) -> None:
    shelf.read()
    clip = entry("clip.avi", [900, 10])
    shelf.index(*title([0, 10], [10, 10]), clip)
    hash_all(shelf)
    fail(shelf, "clip.avi", "VIDEO_TS/VTS_01_1.VOB")
    before = hashes(shelf)
    assert [h[1] for h in before] == [sha(BYTES[:20]), None, sha(BYTES[900:910])]
    reads.clear()
    shelf.index(*reversed(title([0, 10], [10, 10])), clip)  # another order is no change
    hash_all(shelf)
    assert (hashes(shelf), reads) == ([before[1], before[0], before[2]], [])

    shelf.index(*title([0, 10], [10, 10], bad={2: [[3, 1]]}), clip)  # the second VOB changed
    assert hashes(shelf) == [(before[0][0], None, None), before[1], before[2]]
    shelf.index(*title([0, 10], [10, 10], [20, 10]), clip)  # and here one more came
    assert hashes(shelf)[0] == (before[0][0], None, None)


def test_first_file_of_a_title_and_its_copy_have_their_own_hashes(shelf: Shelf) -> None:
    """The title's hash sits on its first row, but is not the hash of that file."""
    shelf.read()
    shelf.index(*title([0, 10], [10, 10]), entry("a.jpg", [0, 10]))
    hash_all(shelf)
    shelf.index(
        *title([0, 10], [10, 10]), entry("a.jpg", [0, 10]), entry("b.jpg", [0, 10]),
        entry("copy.vob", [0, 10]),
    )  # fmt: skip
    hash_all(shelf)
    one = sha(BYTES[:10])
    assert [h[1] for h in hashes(shelf)] == [sha(BYTES[:20]), None, one, one, one]


def test_photos_are_hashed_first_then_one_large_item_a_slice(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, seen = [0], []

    def tick(at: int) -> None:  # a block takes a second
        clock[0] += 1
        seen.append(at)

    on_block(monkeypatch, tick)
    monkeypatch.setattr(disc_files, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(jobs, "SLICE_SECONDS", 3.0)
    monkeypatch.setattr(disc_files, "MAX_HASH", 2000)  # of a photo
    shelf.read()
    shelf.index(
        *title([10000, 5000], [20000, 5000]), entry("clip.avi", [40000, 4000]),
        entry("a.jpg", [0, 2000]),
    )  # fmt: skip
    with pytest.raises(jobs.Again):
        disc_files.hash_job({"disc_id": shelf.id})
    assert seen == [0, 0] + [10000] * 5 + [20000] * 5
    seen.clear()
    disc_files.hash_job({"disc_id": shelf.id})
    assert seen == [40000] * 4
    want = [sha(BYTES[10000:15000] + BYTES[20000:25000]), None, sha(BYTES[40000:44000])]
    assert [h[1] for h in hashes(shelf)] == [*want, sha(BYTES[:2000])]


def test_hostile_title_sets_cost_a_bounded_read(
    shelf: Shelf, reads: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Overlapping and repeated files: the budget of the disc holds, and no file is left out."""
    whole = SECTORS * SECTOR
    shelf.read()
    same = title([0, 100])[0]
    twice = title(*[[0, whole // 2]] * 3)  # 1.5 times the disc
    shelf.index(
        *[same] * 300,  # the same name, again and again
        *(entry(f"VIDEO_TS/VTS_01_{n}.VOB", [n, 1]) for n in range(10, 300)),
        *(f | {"path": f["path"].replace("_01_", "_02_")} for f in twice),
        *(entry(f"{n}.avi", [0, whole], bad=[[n, 1]]) for n in range(5)),
    )
    found = titles(shelf)
    assert len(found) == 300 + 290 + 1 + 5
    assert max(len(i) for i in found) == 3
    hash_all(shelf)
    by_path = {path: (digest is not None, error) for path, digest, error in hashes(shelf)}
    assert by_path["VIDEO_TS/VTS_02_1.VOB"] == (False, "too_large")
    assert [by_path[f"{n}.avi"][0] for n in range(5)] == [True, True, True, False, False]
    assert len(reads) == 1 + 290 + 3
    assert all(h[1] == sha(BYTES[:100]) for h in hashes(shelf) if h[0] == same["path"])


def test_disc_indexed_before_videos_were_imported(shelf: Shelf) -> None:
    """Its rows have no items yet: the start of the app names them and queues the hashes."""
    shelf.read()
    shelf.index(entry("a.jpg", [0, 1]), *title([0, 10], [10, 10]), entry("VIDEO_TS/VTS_01_0.VOB"))
    hash_all(shelf)
    with shelf.db() as s:
        for f in s.scalars(select(DiscFile).where(DiscFile.kind == "video")):
            f.item = f.sha256 = None
        s.commit()
    assert titles(shelf) == []
    engine = shelf.client.app.state.engine  # type: ignore[attr-defined]
    queued: list[str] = []
    with pytest.MonkeyPatch.context() as m:
        m.setattr(disc_files, "queue_hash", lambda db, disc_id: queued.append(disc_id))
        disc_files.queue_missing_hashes(engine)
        assert (queued, [len(i) for i in titles(shelf)]) == ([shelf.id], [2])
        hash_all(shelf)
        disc_files.queue_missing_hashes(engine)
        assert queued == [shelf.id]
        # nothing can be recovered of it, so there is no hash to wait for
        shelf.index(entry("x.avi", [0, 5], bad=[[0, 5]]))
        queued.clear()  # by the index
        disc_files.queue_missing_hashes(engine)
        assert queued == []


def test_films_that_v1_30_0_took_for_other_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path(immascan_api.db.__file__)
    shutil.copytree(
        real.parent / "migrations", tmp_path / "migrations", ignore=from_revision("0019")
    )
    engine = make_engine(tmp_path / "old.db")
    monkeypatch.setattr(immascan_api.db, "__file__", str(tmp_path / "db.py"))
    migrate(engine)
    paths = ["SD_VIDEO/MOV001.MOD", "a/x.Tod", "x.flv", "a.mod/readme", "a/._x.mod", "x.doc"]
    disc = (
        "INSERT INTO discs (id, identity, media, info, sector_bytes, sectors, created_at, counts)"
        " VALUES ('{0}', '{0}', 'cd', '{{}}', 2048, 9, 'n', '{1}')"
    )
    with engine.begin() as c:
        c.exec_driver_sql(disc.format("d", '{"photo": 0, "video": 1, "other": 6, "lost": 0}'))
        c.exec_driver_sql(disc.format("new", "null"))
        for i, (path, kind) in enumerate([("a.avi", "video"), *((p, "other") for p in paths)]):
            c.exec_driver_sql(
                "INSERT INTO disc_files (id, disc_id, path, size, kind, extents, bad,"
                " damaged_bytes) VALUES (?, 'd', ?, 5, ?, '[]', '[]', 0)", (str(i), path, kind)
            )  # fmt: skip
    monkeypatch.setattr(immascan_api.db, "__file__", str(real))
    migrate(engine)
    disc_files.queue_missing_hashes(engine)
    with Session(engine) as s:
        found = {f.path: (f.kind, f.item) for f in s.scalars(select(DiscFile))}
        counts = {d.id: d.counts for d in s.scalars(select(Disc))}
    films = ["a.avi", *paths[:3]]
    assert found == {p: ("video", p) for p in films} | {p: ("other", None) for p in paths[3:]}
    assert counts == {"d": {"photo": 0, "video": 4, "other": 3, "lost": 0}, "new": None}
    engine.dispose()


VCD = b"\0" + b"\xff" * 10 + b"\0\0\2\0\2"  # the start of a raw sector


def test_data_files_are_looked_at_before_they_count(
    shelf: Shelf, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Many programs and games call their data .dat, and Video CDs their film; .mod is music or a
    camcorder's film, .ts a program's text or broadcast."""
    monkeypatch.setattr(disc_files, "NO_FILM", 5 * SECTOR)
    shelf.read()
    starts = {0: VCD, 10: b"\0\0\x01\xba", 20: b"[settings]" * 1100, 30: b"RIFF\0\0\0\0CDXA"}
    with disc_store.image(shelf.data, shelf.id).open("r+b") as image:
        for sector, head in starts.items():
            image.seek(sector * SECTOR)
            image.write(head)
        image.seek(50 * SECTOR + 1080)
        image.write(b"M.K.")  # music
    files = [
        entry("AVSEQ01.DAT", [0, 5000]),
        entry("AVSEQ02.DAT", [10 * SECTOR, 5000]),
        entry("AVSEQ03.DAT", [30 * SECTOR, 100], [30 * SECTOR + 100, 5000]),
        entry("text.dat", [20 * SECTOR, 5 * SECTOR]),
        entry("small.dat", [40 * SECTOR, 5000]),
        entry("world.dat", [40 * SECTOR, 5 * SECTOR]),
        entry("hole.dat", [40 * SECTOR, 5 * SECTOR], bad=[[4095, 1]]),
        entry("hole_later.dat", [40 * SECTOR, 5 * SECTOR], bad=[[4096, 1]]),
        entry("other.avi", [40 * SECTOR, 5000]),
        entry("app.ts", [20 * SECTOR, 5 * SECTOR]),
        entry("song.mod", [50 * SECTOR, 5 * SECTOR]),
        entry("MOV001.MOD", [10 * SECTOR, 5000]),
        entry("cut.ts", [40 * SECTOR, 5 * SECTOR]),
    ]
    said = {
        "AVSEQ01.DAT": "unreadable", "text.dat": "not_video", "small.dat": "not_video",
        "world.dat": "unknown_data", "hole_later.dat": "unknown_data",
        "app.ts": "not_video", "song.mod": "not_video", "cut.ts": "unknown_data",
    }  # fmt: skip

    def errors() -> dict[str, str]:
        return {path: error for path, _, error in hashes(shelf) if error}

    shelf.index(*files)
    assert errors() == said
    with shelf.db() as s:  # as an index before m37 left them
        s.execute(update(DiscFile).values(import_error=None))
        s.commit()
    hash_all(shelf)
    assert errors() == said
    assert {path for path, digest, _ in hashes(shelf) if digest} == {
        "AVSEQ02.DAT", "AVSEQ03.DAT", "hole.dat", "other.avi", "MOV001.MOD",
    }  # fmt: skip


def test_only_so_many_videos_of_a_disc(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every look at the disc reads them all. Data files are the first to go."""
    monkeypatch.setattr(disc_files, "MAX_VIDEOS", 3)
    shelf.read()
    clips = [entry(f"{n}.avi", [n, 1]) for n in range(2)]
    shelf.index(entry("a.dat", [0, 5]), entry("b.dat", [1, 5]), entry("a.jpg", [9, 1]), *clips)

    def left_out() -> list[str]:
        return [path for path, _, error in hashes(shelf) if error == "too_many"]

    assert left_out() == ["b.dat"] and len(titles(shelf)) == 3
    shelf.index(*[clips[0]] * 5)  # one name, again and again
    assert (len(left_out()), len(titles(shelf))) == (2, 3)
    shelf.index(*clips, *title([0, 10], [10, 10]))
    assert (left_out(), len(titles(shelf))) == (["VIDEO_TS/VTS_01_2.VOB"], 3)
    monkeypatch.setattr(disc_files, "MAX_VIDEOS", 9)
    shelf.index(*clips, *title([0, 10], [10, 10]))
    assert (left_out(), len(titles(shelf))) == ([], 3)


def test_content_from_a_place_on() -> None:
    image = io.BytesIO(BYTES)
    args: Any = ([[100, 50], [None, 30], [400, 60]], [[10, 5], [45, 10], [139, 1]], 150)
    whole = b"".join(disc_files.content(image, *args))
    assert len(whole) == 150
    for start in range(151):
        assert b"".join(disc_files.content(image, *args, start)) == whole[start:]


def test_a_hash_in_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(disc_files, "STEP", 100)
    for size in (0, 1, 99, 100):
        chain = disc_files.Chain()
        chain.add(BYTES[:size])
        assert chain.hexdigest() == sha(BYTES[:size])
    want = sha(
        bytes.fromhex(sha(bytes.fromhex(sha(BYTES[:100])) + BYTES[100:200])) + BYTES[200:250]
    )
    for n in (1, 7, 100, 250):
        chain = disc_files.Chain()
        for at in range(0, 250, n):
            chain.add(BYTES[at : min(at + n, 250)])
            if at + n < 250:
                there = chain.mark[0]
                again = disc_files.Chain(*chain.mark)
                again.add(BYTES[there:250])
                assert again.hexdigest() == want
        assert chain.hexdigest() == want
