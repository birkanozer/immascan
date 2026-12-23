import io
import json
import os
import re
import struct
import threading
import time
import tracemalloc
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from immascan_api import disc_files, disc_store
from immascan_api.disc_store import SECTOR
from immascan_api.jobs import JobError
from immascan_api.models import Disc, DiscFile, Job
from sqlalchemy import select
from sqlalchemy.orm import Session

pytestmark = pytest.mark.usefixtures("ripper")
SECTORS = 100
BYTES = os.urandom(SECTORS * SECTOR)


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
def shelf(app_client: TestClient, data_dir: Path, ripper: Path) -> Shelf:
    return Shelf(app_client, data_dir, ripper)


def test_index_job_fills_the_table(shelf: Shelf) -> None:
    shelf.read()
    shelf.index(
        entry("Doğum günü/ŞÜKRÜ.JPG", [0, 5000], bad=[[4096, 904]], mtime="2006-07-08T10:00:00Z"),
        entry("VIDEO_TS/VTS_01_1.VOB", [8192, 100], mtime="not a date"),
        entry("readme", [0, 10]),
        entry("empty.txt"),
    )
    items = shelf.items()
    assert [(i["path"], i["size"], i["kind"], i["damaged_bytes"]) for i in items] == [
        ("Doğum günü/ŞÜKRÜ.JPG", 5000, "photo", 904),
        ("VIDEO_TS/VTS_01_1.VOB", 100, "video", 0),
        ("readme", 10, "other", 0),
        ("empty.txt", 0, "other", 0),
    ]
    assert [i["mtime"] for i in items[:2]] == ["2006-07-08T10:00:00+00:00", None]
    out = shelf.client.get(f"/api/discs/{shelf.id}").json()
    assert out["counts"] == {"photo": 1, "video": 1, "other": 2, "damaged": 1}
    assert [i["path"] for i in shelf.items("?kind=video")] == ["VIDEO_TS/VTS_01_1.VOB"]
    page = shelf.get("files?limit=3").json()
    rest = shelf.get(f"files?limit=3&cursor={page['next_cursor']}").json()
    assert ([i["path"] for i in rest["items"]], rest["next_cursor"]) == (["empty.txt"], None)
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
