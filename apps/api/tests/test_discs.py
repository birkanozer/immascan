import errno
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import CSRF, PASSWORD, reader
from fastapi.testclient import TestClient
from immascan_api import agents, disc_store, discs
from immascan_api.disc_store import FILM, SECTOR, SectorMap
from immascan_api.main import create_app
from immascan_api.models import Disc, Job
from sqlalchemy import select
from sqlalchemy.event import listen, remove
from sqlalchemy.orm import Session

pytestmark = pytest.mark.usefixtures("ripper")  # every end of a read queues an index job
SECTORS = 6000
PIXELS = os.urandom(SECTORS * SECTOR)
FILMS = os.urandom(SECTORS * FILM)


def info(**kw: Any) -> dict[str, Any]:
    return {
        "media": "dvd",
        "sector_bytes": SECTOR,
        "sectors": SECTORS,
        "label": "FOTO_2006",
        "sessions": [{"first_lba": 0}],
        "tracks": [{"n": 1, "lba": 0, "sectors": SECTORS, "kind": "data"}],
        "volume_sha256": "ab" * 32,
        "encrypted": False,
    } | kw


class Bench:
    """The user's client and one reader with a drive, as the real ones talk to the API."""

    films = False  # the reader can read those of a Video CD

    def __init__(self, user: TestClient, agent: TestClient, drive: str = "sr0") -> None:
        self.user, self.agent, self.drive = user, agent, drive

    def insert(self, **kw: Any) -> str:
        r = self.agent.post("/api/agent/discs", json={"drive": self.drive, "info": info(**kw)})
        assert r.status_code == 200, r.text
        disc = str(r.json()["disc_id"])
        self.poll(disc)
        return disc

    def poll(self, disc: str | None, state: str = "ready", **kw: Any) -> dict[str, Any]:
        drive = {"id": self.drive, "model": "Fake", "state": state, "disc_id": disc} | kw
        body = {"protocol": 1, "version": "1", "drives": [drive]}
        if self.films:  # an old one does not know the field
            body["films"] = True
        r = self.agent.post("/api/agent/poll", json=body)
        assert r.status_code == 200, r.text
        return dict(r.json())

    def me(self) -> str:
        """The id of this reader: the one whose poll was the last."""
        agents = self.user.get("/api/agents").json()["items"]
        return str(max(agents, key=lambda a: a["last_seen"] or "")["id"])

    def ask(self, disc: str, what: str = "read") -> Any:
        self.poll(disc)
        body = {"agent_id": self.me(), "drive": self.drive}
        return self.user.post(f"/api/discs/{disc}/{what}", json=body)

    def start(self, disc: str, what: str = "read") -> str:
        """Ask for the read; its run id."""
        r = self.ask(disc, what)
        assert r.status_code == 200, r.text
        want = next(w for w in self.poll(disc)["want"] if w["disc_id"] == disc)
        assert (want["drive"], want["mode"]) == (self.drive, what)
        return str(want["run"])

    def put(self, disc: str, lba: int, body: bytes, sha: str | None = None) -> Any:
        headers = {"X-Sha256": sha or hashlib.sha256(body).hexdigest()}
        return self.agent.put(
            f"/api/agent/discs/{disc}/sectors/{lba}", content=body, headers=headers
        )

    def send(self, disc: str, lba: int, count: int) -> Any:
        return self.put(disc, lba, PIXELS[lba * SECTOR : (lba + count) * SECTOR])

    def film(self, disc: str, lba: int, count: int = 0, body: bytes | None = None) -> Any:
        body = FILMS[lba * FILM : (lba + count) * FILM] if body is None else body
        headers = {"X-Sha256": hashlib.sha256(body).hexdigest()}
        return self.agent.put(f"/api/agent/discs/{disc}/films/{lba}", content=body, headers=headers)

    def marks(self, disc: str, *ranges: tuple[int, int, str]) -> Any:
        return self.agent.post(f"/api/agent/discs/{disc}/marks", json={"ranges": ranges})

    def finish(self, disc: str, run: str, outcome: str = "done") -> None:
        body = {"run": run, "outcome": outcome}
        assert self.agent.post(f"/api/agent/discs/{disc}/finish", json=body).status_code == 204

    def map(self, disc: str) -> dict[str, Any]:
        r = self.agent.get(f"/api/agent/discs/{disc}/map")
        assert r.status_code == 200, r.text
        return dict(r.json())

    def out(self, disc: str) -> dict[str, Any]:
        return dict(self.user.get(f"/api/discs/{disc}").json())


@pytest.fixture
def bench(app_client: TestClient, agent: TestClient) -> Bench:
    return Bench(app_client, agent)


@pytest.fixture
def second(app_client: TestClient, bench: Bench, data_dir: Path) -> Bench:
    """The server's own reader."""
    return Bench(app_client, reader(app_client, (data_dir / "ripper/key").read_text()), "usb")


def detail(r: Any) -> tuple[int, str]:
    return r.status_code, r.json()["detail"]


def image(data_dir: Path, disc: str) -> bytes:
    return (data_dir / "discs" / disc / "image.bin").read_bytes()


# --- the sector map ---


def test_map_marks_merge_and_keep_the_higher_rank() -> None:
    m = SectorMap(100)
    m.mark(10, 10, "good")
    m.mark(20, 10, "good")
    assert m.ranges == [(0, 10, "unread"), (10, 20, "good"), (30, 70, "unread")]
    m.mark(0, 100, "bad")
    assert m.ranges == [(0, 10, "bad"), (10, 20, "good"), (30, 70, "bad")]
    m.mark(5, 50, "skipped")  # lower than everything there
    assert m.missing(0, 40) == [(0, 10), (30, 10)]
    m.retry()
    assert m.ranges == [(0, 10, "skipped"), (10, 20, "good"), (30, 70, "skipped")]
    m.mark(0, 100, "good")
    assert m.ranges == [(0, 100, "good")]


def test_forget_is_the_only_way_back() -> None:
    for lba, count in ((0, 100), (0, 10), (5, 1), (10, 20), (15, 60), (99, 1)):
        m = SectorMap(100)
        for start, state in ((10, "good"), (30, "bad"), (50, "good"), (70, "skipped")):
            m.mark(start, 15, state)
        plain = [s for _, n, s in m.ranges for _ in range(n)]
        m.forget(lba, count)
        plain[lba : lba + count] = ["unread"] * count
        assert [s for _, n, s in m.ranges for _ in range(n)] == plain
        assert all(x[2] != y[2] for x, y in zip(m.ranges, m.ranges[1:], strict=False))
        assert SectorMap.parse(json.dumps(m.json()).encode(), 100).ranges == m.ranges
    with pytest.raises(ValueError):
        m.forget(99, 2)


def test_map_equals_a_plain_list_of_sectors() -> None:
    """Many random marks give what a list with one state per sector gives."""
    states = list(disc_store.RANK)
    m, plain = SectorMap(64), ["unread"] * 64
    noise = hashlib.shake_128(b"map").digest(3 * 2000)
    for a, b, c in zip(noise[::3], noise[1::3], noise[2::3], strict=True):
        lba, state = a % 64, states[c % 3 if c % 16 else 3]
        count = 1 + b % (64 - lba) % 9
        m.mark(lba, count, state)
        for i in range(lba, lba + count):
            plain[i] = max(plain[i], state, key=disc_store.RANK.__getitem__)
        if a == b:  # start over now and then, or everything ends up good
            m, plain = SectorMap(64), ["unread"] * 64
        assert [s for _, n, s in m.ranges for _ in range(n)] == plain
        assert all(x[2] != y[2] for x, y in zip(m.ranges, m.ranges[1:], strict=False))
        assert SectorMap.parse(json.dumps(m.json()).encode(), 64).ranges == m.ranges


@pytest.mark.parametrize(
    "ranges",
    [
        [[0, 5, "good"]],  # short
        [[0, 5, "good"], [6, 4, "bad"]],  # a gap
        [[0, 5, "good"], [4, 6, "bad"]],  # an overlap
        [[0, 5, "good"], [5, 6, "bad"]],  # past the end
        [[0, 10, "fine"]],
        [[0, 10]],
        5,
    ],
)
def test_damaged_map_is_refused(ranges: Any) -> None:
    doc = {"v": 1, "sector_bytes": SECTOR, "sectors": 10, "ranges": ranges}
    with pytest.raises(ValueError):
        SectorMap.parse(json.dumps(doc).encode(), 10)


def test_strip_shows_the_worst_state_per_cell() -> None:
    m = SectorMap(1000)
    m.mark(0, 1000, "good")
    assert set(disc_store.strip(m)) == {"good"}
    m = SectorMap(1000, [(0, 499, "good"), (499, 1, "bad"), (500, 500, "unread")])
    cells = disc_store.strip(m)
    assert (len(cells), cells[98:101]) == (200, ["good", "bad", "unread"])
    small = disc_store.strip(SectorMap(3, [(0, 1, "good"), (1, 1, "bad"), (2, 1, "good")]))
    assert (len(small), small[0], small[100], small[199]) == (200, "good", "bad", "good")


# --- what the reader sends ---


def test_chunk_then_map_good(bench: Bench, data_dir: Path) -> None:
    disc = bench.insert()
    assert bench.out(disc)["state"] == "new"
    assert bench.map(disc)["ranges"] == [[0, SECTORS, "unread"]]
    assert bench.map(disc)["check"] == []
    run = bench.start(disc)
    assert bench.send(disc, 1000, 2048).status_code == 204
    assert bench.map(disc)["ranges"] == [
        [0, 1000, "unread"], [1000, 2048, "good"], [3048, SECTORS - 3048, "unread"],
    ]  # fmt: skip
    assert (
        image(data_dir, disc)[1000 * SECTOR : 3048 * SECTOR]
        == (PIXELS[1000 * SECTOR : 3048 * SECTOR])
    )
    bench.poll(disc, "reading", **{"pass": 1, "lba": 3048, "bytes_per_s": 5e6})
    out = bench.out(disc)
    assert (out["state"], out["good_bytes"]) == ("reading", 2048 * SECTOR)
    assert out["progress"] == {
        "agent_id": bench.me(), "drive": "sr0", "pass": 1, "lba": 3048, "bytes_per_s": 5_000_000,
    }  # fmt: skip
    for lba in (0, 3048, 5096):
        assert bench.send(disc, lba, min(2048, SECTORS - lba)).status_code == 204
    bench.finish(disc, run)
    out = bench.out(disc)
    assert (out["state"], out["last_error"], out["progress"]) == ("done", None, None)
    assert out["last_read_at"]
    assert image(data_dir, disc) == PIXELS
    assert bench.poll(disc)["want"] == []


def test_wrong_sha_or_size_or_range_refused(bench: Bench) -> None:
    disc = bench.insert()
    bench.start(disc)
    block = PIXELS[:SECTOR]
    for r in (
        bench.put(disc, 0, block, "0" * 64),
        bench.put(disc, 0, block[:-1]),
        bench.put(disc, 0, b""),
        bench.put(disc, SECTORS, block),
        bench.put(disc, SECTORS - 1, block * 2),
        bench.put(disc, -1, block),
        bench.put(disc, 0, block * 2049),
        bench.marks(disc, (SECTORS - 1, 2, "bad")),
        bench.marks(disc, (0, 0, "bad")),
    ):
        assert detail(r) == (422, "chunk_invalid")
    assert bench.marks(disc, (0, 1, "good")).status_code == 422  # only sectors make it good
    assert bench.map(disc)["ranges"] == [[0, SECTORS, "unread"]]


def test_good_is_never_lowered(bench: Bench, data_dir: Path) -> None:
    disc = bench.insert()
    bench.start(disc)
    bench.send(disc, 10, 10)
    bench.marks(disc, (0, 30, "bad"))
    assert bench.put(disc, 5, b"\1" * SECTOR * 20).status_code == 204  # overlaps the good part
    data = image(data_dir, disc)
    assert data[10 * SECTOR : 20 * SECTOR] == PIXELS[10 * SECTOR : 20 * SECTOR]
    assert data[5 * SECTOR : 10 * SECTOR] == b"\1" * SECTOR * 5
    assert data[20 * SECTOR : 25 * SECTOR] == b"\1" * SECTOR * 5
    assert bench.map(disc)["ranges"][:3] == [[0, 5, "bad"], [5, 20, "good"], [25, 5, "bad"]]


def test_resume_after_restart_returns_the_same_map(data_dir: Path) -> None:
    ranges = []
    for life in range(2):
        with TestClient(create_app(), headers=CSRF) as c:
            if not life:
                c.post("/api/setup", json={"password": PASSWORD})
            c.post("/api/login", json={"password": PASSWORD})
            bench = Bench(c, reader(c, (data_dir / "ripper/key").read_text()))
            disc = bench.insert()
            if not life:
                bench.start(disc)
                bench.send(disc, 0, 100)
                bench.marks(disc, (100, 50, "skipped"))
            ranges.append(bench.map(disc)["ranges"])
            assert [w["disc_id"] for w in bench.poll(disc)["want"]] == [disc]  # still wanted
            assert bench.send(disc, 200, 1).status_code == 204
    assert ranges[1][:2] == ranges[0][:2] == [[0, 100, "good"], [100, 50, "skipped"]]


def test_crash_between_image_and_map_leaves_range_unread(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc_store.prepare(data_dir, "d", info(), SECTORS)
    disc_store.write(data_dir, "d", SECTORS, 0, PIXELS[: 10 * SECTOR])

    def crash(*_: Any) -> None:
        raise RuntimeError("power cut")

    with monkeypatch.context() as patch, pytest.raises(RuntimeError):
        patch.setattr(disc_store, "_replace", crash)
        disc_store.write(data_dir, "d", SECTORS, 10, PIXELS[10 * SECTOR : 20 * SECTOR])
    m = disc_store.load_map(data_dir, "d", SECTORS)
    assert m.ranges == [(0, 10, "good"), (10, SECTORS - 10, "unread")]


def test_lost_image_takes_its_map_along(data_dir: Path) -> None:
    disc_store.prepare(data_dir, "d", info(), SECTORS)
    disc_store.write(data_dir, "d", SECTORS, 0, PIXELS[:SECTOR])
    disc_store.image(data_dir, "d").unlink()
    disc_store.prepare(data_dir, "d", info(), SECTORS)
    assert disc_store.load_map(data_dir, "d", SECTORS).count("good") == 0


def test_image_that_a_crash_left_short_is_extended(data_dir: Path) -> None:
    disc_store.prepare(data_dir, "d", info(), SECTORS)
    disc_store.write(data_dir, "d", SECTORS, 0, PIXELS[:SECTOR])
    os.truncate(disc_store.image(data_dir, "d"), SECTOR)
    disc_store.prepare(data_dir, "d", info(), SECTORS)
    data = image(data_dir, "d")
    assert (len(data), data[:SECTOR]) == (SECTORS * SECTOR, PIXELS[:SECTOR])
    assert disc_store.load_map(data_dir, "d", SECTORS).count("good") == 1


def test_same_disc_on_another_agent_is_one_record(bench: Bench, second: Bench) -> None:
    disc = bench.insert()
    assert second.insert(label=None) == disc  # the label is not part of the identity
    assert second.insert(volume_sha256=None) != disc
    assert len(bench.user.get("/api/discs").json()["discs"]) == 2


def test_check_ranges_are_good_and_not_zero(bench: Bench) -> None:
    disc = bench.insert()
    bench.start(disc)
    bench.put(disc, 0, bytes(2048 * SECTOR))
    assert bench.map(disc)["check"] == []  # any blank area looks like that
    bench.send(disc, 3000, 2000)
    checks = bench.map(disc)["check"]
    assert len(checks) == 3
    for c in checks:
        assert c["lba"] >= 3000 and c["lba"] + c["count"] <= 5000
        part = PIXELS[c["lba"] * SECTOR : (c["lba"] + c["count"]) * SECTOR]
        assert c["sha256"] == hashlib.sha256(part).hexdigest()


def test_start_of_a_track_is_compared_only_if_there_is_nothing_else(bench: Bench) -> None:
    """There a Video CD has padding that reads differently every time."""
    tracks = [
        {"n": 1, "lba": 0, "sectors": 3000, "kind": "data"},
        {"n": 2, "lba": 3000, "sectors": 1000, "kind": "video_cd"},
        {"n": 3, "lba": 4000, "sectors": 2000, "kind": "data"},
    ]
    disc = bench.insert(tracks=tracks)
    bench.start(disc)
    bench.send(disc, 0, 16)
    assert bench.map(disc)["check"][0]["lba"] == 0
    bench.send(disc, 16, 3)
    assert [c["lba"] for c in bench.map(disc)["check"]] == [16, 17, 18]
    bench.send(disc, 4000, 30)
    checks = bench.map(disc)["check"]
    assert len(checks) == 3
    for c in checks:
        assert 16 <= c["lba"] < 19 or 4016 <= c["lba"] < 4030


def test_mismatch_makes_a_second_record_and_leaves_the_first_image_unchanged(
    bench: Bench, data_dir: Path
) -> None:
    first = bench.insert()
    run = bench.start(first)
    bench.send(first, 0, 100)
    bench.finish(first, run)
    before = image(data_dir, first)
    run = bench.start(first)

    def ask_other(disc: str, **kw: Any) -> Any:
        body = {"drive": "sr0", "info": info(**kw)}
        return bench.agent.post(f"/api/agent/discs/{disc}/mismatch", json=body)

    assert detail(ask_other(first, sectors=5)) == (422, "disc_info_invalid")
    other = ask_other(first).json()["disc_id"]
    assert other != first
    want = bench.poll(other)["want"]  # the read the user asked for goes on over there
    assert [(w["disc_id"], w["mode"]) for w in want] == [(other, "read")]
    assert want[0]["run"] != run
    assert detail(bench.send(first, 200, 1)) == (409, "disc_not_wanted")
    assert bench.put(other, 0, b"\2" * SECTOR).status_code == 204
    assert image(data_dir, first) == before
    assert bench.out(first)["state"] == "stopped"
    bench.finish(other, want[0]["run"])
    # put in again, the second disc is found again; a third one gets its own
    bench.poll(None, "empty")
    assert bench.insert() == other
    assert ask_other(other).json()["disc_id"] == first
    assert ask_other(first).json()["disc_id"] not in (first, other)


def mismatch(bench: Bench, disc: str, **kw: Any) -> str:
    body = {"drive": bench.drive, "info": info(**kw)}
    r = bench.agent.post(f"/api/agent/discs/{disc}/mismatch", json=body)
    assert r.status_code == 200, r.text
    return str(r.json()["disc_id"])


def read_some(bench: Bench, lba: int = 0, **kw: Any) -> str:
    """A disc of which a part was read; its record."""
    disc = bench.insert(**kw)
    run = bench.start(disc)
    assert bench.send(disc, lba, 100).status_code == 204
    bench.finish(disc, run)
    return disc


UNREADABLE: dict[str, Any] = {"volume_sha256": None, "label": None}


def test_disc_is_known_again_when_one_drive_cannot_read_its_volume(
    bench: Bench, second: Bench
) -> None:
    disc = read_some(bench)
    assert second.insert(**UNREADABLE) == disc
    assert bench.map(disc)["volume_sha256"] == "ab" * 32  # and the hash is not lost
    assert second.insert() == disc


def test_hash_is_stored_once_the_reader_has_compared_the_disc(bench: Bench, second: Bench) -> None:
    disc = read_some(bench, **UNREADABLE)
    assert second.insert() == disc
    assert second.map(disc)["volume_sha256"] is None  # it could still be a look-alike
    second.start(disc)
    assert second.send(disc, 200, 1).status_code == 204
    assert second.map(disc)["volume_sha256"] == "ab" * 32
    assert second.out(disc)["label"] == "FOTO_2006"
    assert bench.insert(volume_sha256="cd" * 32) != disc


def test_hash_of_a_look_alike_is_not_stored(bench: Bench, second: Bench) -> None:
    disc = read_some(bench, **UNREADABLE)
    assert second.insert() == disc
    second.start(disc)
    other = mismatch(second, disc)
    assert other != disc
    assert second.send(other, 0, 1).status_code == 204
    assert second.map(disc)["volume_sha256"] is None
    assert second.map(other)["volume_sha256"] == "ab" * 32
    assert second.insert() == other


def test_different_known_volumes_never_match(bench: Bench, second: Bench) -> None:
    disc = read_some(bench)
    assert second.insert(volume_sha256="cd" * 32) != disc


@pytest.mark.parametrize("content", [None, b"", bytes(100 * SECTOR)])
def test_record_with_nothing_to_compare_is_not_guessed(
    bench: Bench, second: Bench, content: bytes | None
) -> None:
    disc = bench.insert()
    if content is not None:
        run = bench.start(disc)
        if content:
            assert bench.put(disc, 0, content).status_code == 204
        bench.finish(disc, run)
    assert second.insert(**UNREADABLE) != disc


def test_no_guess_between_several_records_but_the_one_last_read_here(
    bench: Bench, second: Bench
) -> None:
    a = read_some(bench)
    b = read_some(second, volume_sha256="cd" * 32)
    third = Bench(bench.user, bench.agent, "other-drive")
    assert third.insert(**UNREADABLE) not in (a, b)


def test_the_record_last_read_in_this_drive_is_taken(bench: Bench, second: Bench) -> None:
    a = read_some(bench)
    b = read_some(second, volume_sha256="cd" * 32)
    assert bench.insert(**UNREADABLE) == a
    assert second.insert(**UNREADABLE) == b


def test_video_cd_track_counts_as_a_data_track(bench: Bench, second: Bench) -> None:
    def track(kind: str) -> list[dict[str, Any]]:
        return [{"n": 1, "lba": 0, "sectors": SECTORS, "kind": kind}]

    disc = read_some(bench, tracks=track("data"))
    assert second.insert(tracks=track("video_cd")) == disc
    assert second.insert(tracks=track("video_cd"), **UNREADABLE) == disc
    assert second.insert(tracks=track("audio")) != disc


@pytest.mark.parametrize(("first", "then"), [("data", "video_cd"), ("video_cd", "data")])
def test_video_cd_marker_read_once_is_kept(
    bench: Bench, data_dir: Path, first: str, then: str
) -> None:
    """Its tracks arrive as good zeros: known as data, the index would call their files whole."""

    def tracks(kind: str) -> list[dict[str, Any]]:
        return [
            {"n": 1, "lba": 0, "sectors": 1000, "kind": "data"},
            {"n": 2, "lba": 1000, "sectors": SECTORS - 1000, "kind": kind},
        ]

    disc = read_some(bench, tracks=tracks(first))
    assert bench.insert(tracks=tracks(then)) == disc
    bench.start(disc)
    told = json.loads((data_dir / "discs" / disc / "info.json").read_text())
    assert told["tracks"] == tracks("video_cd")
    out = bench.out(disc)
    assert (out["skipped_tracks"], out["films"]) == (0, "missing")


@pytest.mark.parametrize("volume", ["ab" * 32, None])
def test_same_wrong_record_is_not_offered_again_after_a_mismatch(
    bench: Bench, second: Bench, volume: str | None
) -> None:
    disc = read_some(bench)
    asked: dict[str, Any] = {"volume_sha256": volume}
    assert second.insert(**asked) == disc
    second.start(disc)
    other = mismatch(second, disc, **asked)
    assert other != disc
    assert second.insert(**asked) == other
    assert second.send(other, 0, 10).status_code == 204
    second.user.post(f"/api/discs/{other}/stop")
    second.poll(None, "empty")  # taken out and put in again
    assert second.insert(**asked) == other
    # the first disc in that drive: compared with the other one, then found
    second.start(other)
    assert mismatch(second, other, **asked) == disc


def test_late_chunk_after_stop_is_kept(bench: Bench) -> None:
    disc = bench.insert()
    run = bench.start(disc)
    bench.send(disc, 0, 100)
    assert bench.user.post(f"/api/discs/{disc}/stop").json()["state"] == "stopped"
    assert bench.send(disc, 100, 100).status_code == 204
    assert bench.marks(disc, (200, 5, "skipped")).status_code == 204
    out = bench.out(disc)
    assert (out["state"], out["good_bytes"]) == ("stopped", 200 * SECTOR)
    assert bench.map(disc)["ranges"][:2] == [[0, 200, "good"], [200, 5, "skipped"]]
    bench.finish(disc, "another run")
    assert bench.send(disc, 205, 1).status_code == 204
    bench.finish(disc, run, "no_medium")  # the user stopped it: that is why it ended
    assert detail(bench.send(disc, 206, 1)) == (409, "disc_not_wanted")
    assert detail(bench.marks(disc, (206, 1, "bad"))) == (409, "disc_not_wanted")
    out = bench.out(disc)
    assert (out["state"], out["last_error"]) == ("stopped", None)


def test_late_chunk_is_in_the_index(bench: Bench) -> None:
    disc = bench.insert()
    bench.start(disc)
    bench.user.post(f"/api/discs/{disc}/stop")

    def jobs() -> list[tuple[str, str]]:
        with Session(bench.user.app.state.engine) as s:  # type: ignore[attr-defined]
            found = s.scalars(select(Job).where(Job.kind == "disc_index").order_by(Job.id))
            return [(j.id, j.status) for j in found]

    end = time.monotonic() + 60
    while jobs()[0][1] != "done":  # the index of the stop is through
        assert time.monotonic() < end
        time.sleep(0.05)
    assert bench.send(disc, 0, 1).status_code == 204
    assert len(jobs()) == 2


def test_late_window_ends_and_is_for_that_reader_only(
    bench: Bench, second: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = bench.insert()
    bench.start(disc)
    bench.user.post(f"/api/discs/{disc}/stop")
    assert detail(second.send(disc, 0, 1)) == (409, "disc_not_wanted")
    second.insert()
    second.start(disc)  # another reader takes over
    assert detail(bench.send(disc, 0, 1)) == (409, "disc_not_wanted")
    second.user.post(f"/api/discs/{disc}/stop")
    clock = discs.monotonic()
    monkeypatch.setattr(discs, "monotonic", lambda: clock + 61)
    assert detail(second.send(disc, 0, 1)) == (409, "disc_not_wanted")


def test_delete_right_after_stop_wins(bench: Bench, data_dir: Path) -> None:
    disc = bench.insert()
    run = bench.start(disc)
    bench.send(disc, 0, 100)
    bench.user.post(f"/api/discs/{disc}/stop")
    assert bench.user.delete(f"/api/discs/{disc}").status_code == 204
    assert detail(bench.send(disc, 100, 1)) == (404, "disc_not_found")
    body = {"run": run, "outcome": "done"}
    r = bench.agent.post(f"/api/agent/discs/{disc}/finish", json=body)
    assert detail(r) == (404, "disc_not_found")
    assert not (data_dir / "discs" / disc).exists()


def low_disk(monkeypatch: pytest.MonkeyPatch, free: int) -> None:
    monkeypatch.setattr(disc_store, "free", lambda _: free)


def test_disk_full_stops_with_507_and_valid_map(
    bench: Bench, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = bench.insert()
    bench.start(disc)
    bench.send(disc, 0, 100)
    low_disk(monkeypatch, 511 << 20)
    assert detail(bench.send(disc, 100, 100)) == (507, "disk_full")
    out = bench.out(disc)
    assert (out["state"], out["last_error"]) == ("stopped", "disk_full")
    assert bench.map(disc)["ranges"] == [[0, 100, "good"], [100, SECTORS - 100, "unread"]]
    assert bench.poll(disc)["want"] == []

    low_disk(monkeypatch, 1 << 40)
    bench.start(disc)

    def full(*_: Any) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "pwrite", full)  # it can also run out during the write
    assert detail(bench.send(disc, 100, 100)) == (507, "disk_full")
    assert bench.map(disc)["ranges"][0] == [0, 100, "good"]


def test_read_refused_without_space(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    disc = bench.insert()
    low_disk(monkeypatch, (1 << 30) + SECTORS * SECTOR - 1)
    assert detail(bench.ask(disc)) == (507, "disk_full")
    low_disk(monkeypatch, (1 << 30) + SECTORS * SECTOR)
    assert bench.ask(disc).status_code == 200


# --- the films of a Video CD ---

VCD = [
    {"n": 1, "lba": 0, "sectors": 1000, "kind": "data"},
    {"n": 2, "lba": 1000, "sectors": 3000, "kind": "video_cd"},
    {"n": 3, "lba": 4000, "sectors": 1500, "kind": "video_cd"},
    {"n": 4, "lba": 5500, "sectors": 500, "kind": "audio"},
]
OLD_MAP = [[0, 400, "good"], [400, 3, "bad"], [403, 5597, "good"]]


def read_old(bench: Bench) -> str:
    """A Video CD as a reader that knows no films leaves it."""
    disc = bench.insert(tracks=VCD)
    run = bench.start(disc)
    assert not bench.map(disc)["films"]
    assert bench.send(disc, 0, 400).status_code == 204
    assert bench.marks(disc, (400, 3, "bad")).status_code == 204
    assert bench.send(disc, 403, 597).status_code == 204
    for lba in range(1000, SECTORS, 1000):
        assert bench.put(disc, lba, bytes(1000 * SECTOR)).status_code == 204
    bench.finish(disc, run)
    out = bench.out(disc)
    assert (out["state"], out["films"]) == ("done", "missing")
    assert bench.map(disc)["ranges"] == OLD_MAP
    return disc


def iso(data_dir: Path, disc: str) -> bytes:
    return image(data_dir, disc)[: SECTORS * SECTOR]


def film(data_dir: Path, disc: str, lba: int, count: int) -> bytes:
    at = SECTORS * SECTOR + lba * FILM
    return image(data_dir, disc)[at : at + count * FILM]


def test_films_of_a_new_disc(bench: Bench, data_dir: Path) -> None:
    bench.films = True
    disc = bench.insert(tracks=VCD)
    assert bench.out(disc)["films"] == "missing"
    run = bench.start(disc)
    assert bench.map(disc)["films"]
    assert bench.user.get("/api/agents").json()["items"][1]["drives"][0]["films"]
    assert json.loads((data_dir / "discs" / disc / "info.json").read_text())["films"] is True
    assert bench.send(disc, 0, 1000).status_code == 204
    assert bench.put(disc, 5500, bytes(500 * SECTOR)).status_code == 204
    for lba, n in ((1000, 1800), (2800, 1200), (4000, 1500)):
        assert bench.film(disc, lba, n).status_code == 204
    bench.finish(disc, run)
    out = bench.out(disc)
    assert (out["state"], out["films"], out["skipped_tracks"]) == ("done", "taken", 1)
    assert film(data_dir, disc, 1000, 4500) == FILMS[1000 * FILM : 5500 * FILM]
    assert iso(data_dir, disc) == PIXELS[: 1000 * SECTOR] + bytes(5000 * SECTOR)
    # another read finds nothing to do
    bench.start(disc)
    assert bench.map(disc)["ranges"] == [[0, SECTORS, "good"]]


def test_an_old_reader_gives_a_disc_without_films(bench: Bench) -> None:
    disc = read_old(bench)
    bench.start(disc)  # with an old reader again: as before
    assert bench.map(disc)["ranges"] == OLD_MAP
    assert not bench.map(disc)["films"]
    assert detail(bench.film(disc, 1000, 5)) == (422, "chunk_invalid")
    assert bench.out(disc)["films"] == "missing"


def test_old_image_gets_its_films_and_keeps_its_data(bench: Bench, data_dir: Path) -> None:
    disc = read_old(bench)
    before = image(data_dir, disc)
    assert len(before) == SECTORS * SECTOR
    old = hashlib.sha256(bench.user.get(f"/api/discs/{disc}/image").content).hexdigest()

    bench.films = True
    run = bench.start(disc)
    told = bench.map(disc)
    data = OLD_MAP[:2]
    assert told["films"]
    assert told["ranges"] == [
        *data, [403, 597, "good"], [1000, 4500, "unread"], [5500, 500, "good"],
    ]  # fmt: skip
    assert iso(data_dir, disc) == before
    assert bench.out(disc)["films"] == "taken"

    # a good sector stays what it is, whatever comes for it later
    assert bench.put(disc, 0, bytes(400 * SECTOR)).status_code == 204
    assert bench.film(disc, 1000, 1000).status_code == 204
    assert bench.film(disc, 1500, body=bytes(700 * FILM)).status_code == 204
    assert bench.marks(disc, (1000, 1300, "bad")).status_code == 204
    want = FILMS[1000 * FILM : 2000 * FILM] + bytes(300 * FILM)
    assert film(data_dir, disc, 1000, 1300) == want
    bench.finish(disc, run)
    assert bench.out(disc)["state"] == "stopped"
    ranges = [[403, 1797, "good"], [2200, 100, "bad"], [2300, 3200, "unread"]]
    assert bench.map(disc)["ranges"] == [*data, *ranges, [5500, 500, "good"]]
    assert iso(data_dir, disc) == before

    # and from now on films are never forgotten again, not by a retry either
    bench.start(disc, "retry")
    states = [(0, 400), (403, 597), (1000, 1200), (5500, 500)]
    m = disc_store.load_map(data_dir, disc, SECTORS)
    assert all(not m.missing(*r) for r in states)
    assert m.count("good") == sum(n for _, n in states)
    assert image(data_dir, disc)[: len(before)] == before

    # the download is the disc without what is behind it
    r = bench.user.get(f"/api/discs/{disc}/image")
    assert int(r.headers["content-length"]) == len(r.content) == SECTORS * SECTOR
    assert hashlib.sha256(r.content).hexdigest() == old


def test_an_old_reader_in_between_changes_nothing(
    bench: Bench, second: Bench, data_dir: Path
) -> None:
    disc = read_old(bench)
    second.films = True
    assert second.insert(tracks=VCD) == disc
    second.start(disc)
    assert second.film(disc, 1000, 1000).status_code == 204
    second.user.post(f"/api/discs/{disc}/stop")
    before, ranges = image(data_dir, disc), bench.map(disc)["ranges"]

    run = bench.start(disc)
    assert bench.put(disc, 403, bytes(1597 * SECTOR)).status_code == 204
    for lba in (2000, 4000):  # over the ends of tracks, too
        assert bench.put(disc, lba, bytes(2000 * SECTOR)).status_code == 204
    # it may take the film for damaged data, when it does not see that this is a Video CD
    assert bench.marks(disc, (990, 3000, "skipped"), (1500, 4100, "bad")).status_code == 204
    assert detail(bench.put(disc, 5000, bytes(1001 * SECTOR))) == (422, "chunk_invalid")
    bench.finish(disc, run)
    assert (image(data_dir, disc), bench.map(disc)["ranges"]) == (before, ranges)
    out = bench.out(disc)
    assert (out["state"], out["films"]) == ("stopped", "taken")

    # the right one goes on where it was
    run = second.start(disc)
    assert second.map(disc)["ranges"] == ranges
    for lba, n in ((2000, 1700), (3700, 300), (4000, 1500)):
        assert second.film(disc, lba, n).status_code == 204
    second.finish(disc, run)
    assert second.out(disc)["state"] == "done"
    assert film(data_dir, disc, 1000, 4500) == FILMS[1000 * FILM : 5500 * FILM]
    assert iso(data_dir, disc) == before[: SECTORS * SECTOR]


def test_what_a_reader_without_the_track_says_of_a_film_is_not_kept(bench: Bench) -> None:
    disc = read_old(bench)
    bench.films = True
    plain = [t | {"kind": "data"} if t["kind"] == "video_cd" else t for t in VCD]
    bench.start(disc)
    assert bench.insert(tracks=plain) == disc  # it cannot tell this time
    assert bench.marks(disc, (300, 3000, "bad")).status_code == 204
    assert bench.map(disc)["ranges"][-2:] == [[1000, 4500, "unread"], [5500, 500, "good"]]
    assert bench.insert(tracks=VCD) == disc
    assert bench.marks(disc, (1000, 30, "bad")).status_code == 204
    assert [1000, 30, "bad"] in bench.map(disc)["ranges"]


@pytest.mark.parametrize("name", ["map.json", "info.json", "commit"])
def test_power_cut_while_films_are_asked_for(
    bench: Bench, data_dir: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Never a film sector that counts as read without its bytes, and the data stays."""
    disc = read_old(bench)
    before, replace = image(data_dir, disc), disc_store._replace
    bench.films = True

    def cut(path: Path, doc: Any) -> None:
        if path.name == name:
            raise RuntimeError("power cut")
        replace(path, doc)

    def commit(*_: Any) -> None:
        raise RuntimeError("power cut")

    with monkeypatch.context() as patch, pytest.raises(RuntimeError):
        patch.setattr(disc_store, "_replace", cut)
        if name == "commit":
            patch.setattr(discs, "new_id", commit)
        bench.ask(disc)
    m = disc_store.load_map(data_dir, disc, SECTORS)
    films = m.missing(1000, 4500)
    told = json.loads((data_dir / "discs" / disc / "info.json").read_text())
    assert films == ([] if name == "map.json" else [(1000, 4500)])
    assert told.get("films", False) == (name == "commit")
    assert bench.out(disc)["films"] == "missing"
    assert iso(data_dir, disc) == before

    # an old reader may be the next: whole again, without films
    old = Bench(bench.user, bench.agent)
    old.start(disc)
    assert not old.map(disc)["films"]
    assert "films" not in json.loads((data_dir / "discs" / disc / "info.json").read_text())
    for lba, n in films:
        for at in range(lba, lba + n, 1500):
            assert old.put(disc, at, bytes(1500 * SECTOR)).status_code == 204
    assert old.map(disc)["ranges"] == OLD_MAP
    old.user.post(f"/api/discs/{disc}/stop")

    bench.start(disc)
    assert bench.map(disc)["films"]
    assert disc_store.load_map(data_dir, disc, SECTORS).missing(1000, 4500) == [(1000, 4500)]
    assert iso(data_dir, disc) == before


def test_power_cut_inside_a_film_then_resume(
    bench: Bench, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench.films = True
    disc = bench.insert(tracks=VCD)
    bench.start(disc)
    assert bench.film(disc, 1000, 100).status_code == 204

    def cut(*_: Any) -> None:
        raise RuntimeError("power cut")

    with monkeypatch.context() as patch, pytest.raises(RuntimeError):
        patch.setattr(disc_store, "_replace", cut)
        bench.film(disc, 1100, 100)
    film_part = [[1000, 100, "good"], [1100, SECTORS - 1100, "unread"]]
    assert bench.map(disc)["ranges"] == [[0, 1000, "unread"], *film_part]
    assert bench.film(disc, 1100, 100).status_code == 204
    assert bench.map(disc)["ranges"][1] == [1000, 200, "good"]
    assert film(data_dir, disc, 1000, 200) == FILMS[1000 * FILM : 1200 * FILM]


@pytest.mark.parametrize(
    ("lba", "size"),
    [
        (1000, 0),
        (1000, FILM - 1),
        (1000, 16 * SECTOR),
        (999, 2 * FILM),  # files before it
        (0, FILM),
        (3999, 2 * FILM),  # over the end of one film into the next
        (5499, 2 * FILM),
        (5500, FILM),  # sound
        (6000, FILM),
        (1 << 40, FILM),
        (-1, FILM),
        (1000, 1805 * FILM),  # more than 4 MiB
    ],
)
def test_wrong_film_chunk_is_refused(bench: Bench, lba: int, size: int) -> None:
    bench.films = True
    disc = bench.insert(tracks=VCD)
    bench.start(disc)
    assert detail(bench.film(disc, lba, body=bytes(size))) == (422, "chunk_invalid")
    url = f"/api/agent/discs/{disc}/films/1000"
    r = bench.agent.put(url, content=bytes(FILM), headers={"X-Sha256": "0" * 64})
    assert detail(r) == (422, "chunk_invalid")
    assert bench.map(disc)["ranges"] == [[0, SECTORS, "unread"]]


def test_films_need_their_space(
    bench: Bench, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disc = read_old(bench)
    before = {p.name: p.read_bytes() for p in (data_dir / "discs" / disc).iterdir()}
    bench.films = True
    need = (1 << 30) + 3 * SECTOR + 4500 * FILM  # with the bad ones of the data track, as always
    low_disk(monkeypatch, need - 1)
    assert detail(bench.ask(disc)) == (507, "disk_full")
    assert bench.out(disc)["films"] == "missing"
    after = {p.name: p.read_bytes() for p in (data_dir / "discs" / disc).iterdir()}
    assert after == before, "nothing was given up for it"
    low_disk(monkeypatch, need)
    bench.start(disc)
    assert bench.film(disc, 1000, 100).status_code == 204
    low_disk(monkeypatch, 511 << 20)
    assert detail(bench.film(disc, 1100, 100)) == (507, "disk_full")
    out = bench.out(disc)
    assert (out["state"], out["last_error"], out["films"]) == ("stopped", "disk_full", "taken")
    low_disk(monkeypatch, 1 << 40)
    bench.start(disc)

    def full(*_: Any) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "pwrite", full)
    assert detail(bench.film(disc, 1100, 100)) == (507, "disk_full")
    want = [[403, 697, "good"], [1100, 4400, "unread"], [5500, 500, "good"]]
    assert bench.map(disc)["ranges"] == [*OLD_MAP[:2], *want]
    assert iso(data_dir, disc) == before["image.bin"]


def test_a_track_that_shows_later_is_taken_too(bench: Bench) -> None:
    """The first time only one of the films was recognized."""
    first = [t | {"kind": "data"} if t["n"] == 3 else t for t in VCD]
    bench.films = True
    disc = bench.insert(tracks=first)
    bench.start(disc)
    assert bench.send(disc, 0, 1000).status_code == 204
    assert bench.film(disc, 1000, 1500).status_code == 204
    assert bench.put(disc, 4000, bytes(1500 * SECTOR)).status_code == 204
    bench.user.post(f"/api/discs/{disc}/stop")
    assert bench.insert(tracks=VCD) == disc
    bench.start(disc)
    want = [[0, 2500, "good"], [2500, 3500, "unread"]]
    assert bench.map(disc)["ranges"] == want


@pytest.mark.parametrize("films", [True, False])
def test_a_reader_cannot_turn_data_into_a_film(
    bench: Bench, second: Bench, data_dir: Path, films: bool
) -> None:
    """One byte that is not zero in what was read of the track, and it stays what it is."""
    plain = [t | {"kind": "data"} if t["n"] == 2 else t for t in VCD]
    disc = bench.insert(tracks=plain)
    run = bench.start(disc)
    assert bench.send(disc, 0, 1000).status_code == 204
    last = bytes(1000 * SECTOR - 1) + b"x"
    assert bench.put(disc, 1000, bytes(1000 * SECTOR)).status_code == 204
    assert bench.put(disc, 2000, last).status_code == 204
    bench.finish(disc, run)
    before, ranges = image(data_dir, disc), bench.map(disc)["ranges"]

    second.films = films
    claim = [t | {"kind": "video_cd"} if t["n"] < 3 else t for t in VCD]
    assert second.insert(tracks=claim) == disc
    second.start(disc)
    told = json.loads((data_dir / "discs" / disc / "info.json").read_text())
    assert [t["kind"] for t in told["tracks"]] == ["data", "data", "video_cd", "audio"]
    # what it sends for that track is dropped, its zeros would be whole files
    assert second.put(disc, 3000, bytes(1000 * SECTOR)).status_code == 204
    if films:
        assert second.film(disc, 3000, 1000).status_code == 204
        assert second.film(disc, 4000, 1000).status_code == 204
        ranges = [
            *ranges[:-1],
            [3000, 1000, "unread"],
            [4000, 1000, "good"],
            [5000, 1000, "unread"],
        ]
    assert second.marks(disc, (0, 4000, "bad")).status_code == 204
    assert second.map(disc)["ranges"] == ranges
    assert image(data_dir, disc)[: SECTORS * SECTOR] == before
    assert bench.out(disc)["films"] == ("taken" if films else "missing")


def test_a_track_that_was_read_as_zeros_becomes_a_film(bench: Bench, data_dir: Path) -> None:
    plain = [t | {"kind": "data"} if t["kind"] == "video_cd" else t for t in VCD]
    disc = bench.insert(tracks=plain)
    bench.start(disc)
    assert bench.send(disc, 0, 1000).status_code == 204
    assert bench.put(disc, 1000, bytes(1500 * SECTOR)).status_code == 204
    # what is not good does not count: the power went before the map
    with disc_store.image(data_dir, disc).open("r+b") as f:
        f.seek(3000 * SECTOR)
        f.write(b"x")
    bench.user.post(f"/api/discs/{disc}/stop")
    bench.films = True
    assert bench.insert(tracks=VCD) == disc
    bench.start(disc)
    assert bench.map(disc)["ranges"] == [[0, 1000, "good"], [1000, 5000, "unread"]]
    assert bench.out(disc)["films"] == "taken"


def test_an_old_film_track_with_content_is_left_alone(bench: Bench, data_dir: Path) -> None:
    """v1.31 took the reader's word, so the record may be wrong already."""
    disc = read_old(bench)
    with disc_store.image(data_dir, disc).open("r+b") as f:
        f.seek(5499 * SECTOR)
        f.write(b"x")
    before = image(data_dir, disc)
    bench.finish(disc, bench.start(disc))
    assert bench.out(disc)["last_error"] is None  # the page asks for a newer reader
    bench.films = True
    run = bench.start(disc)
    assert not bench.map(disc)["films"]
    bench.finish(disc, run)
    assert (bench.map(disc)["ranges"], image(data_dir, disc)) == (OLD_MAP, before)
    out = bench.out(disc)
    assert (out["films"], out["last_error"]) == ("missing", "films_not_read")


def test_the_first_track_is_never_a_film(bench: Bench, data_dir: Path) -> None:
    bench.films = True
    disc = bench.insert(tracks=[t | {"kind": "video_cd"} for t in VCD[:1]])
    bench.start(disc)
    assert bench.out(disc)["films"] == "none"
    assert not bench.map(disc)["films"]
    assert bench.put(disc, 0, bytes(1000 * SECTOR)).status_code == 204
    assert bench.map(disc)["ranges"] == [[0, SECTORS, "unread"]]


def test_a_film_is_never_compared(bench: Bench) -> None:
    bench.films = True
    disc = bench.insert(tracks=VCD)
    bench.start(disc)
    assert bench.film(disc, 1000, 1500).status_code == 204
    assert bench.map(disc)["check"] == []
    bench.send(disc, 0, 10)  # only the start of the disc: still nothing of the film
    assert {c["lba"] for c in bench.map(disc)["check"]} <= set(range(10))
    bench.send(disc, 10, 500)
    checks = bench.map(disc)["check"]
    assert len(checks) == 3
    assert all(16 <= c["lba"] < 510 for c in checks)


def api_restarts(bench: Bench) -> None:
    """The API alone: the readers go on, and what it had only in memory is gone."""
    for memory in (agents.seen, agents.rejected, discs._late, bench.user.app.state.agents):  # type: ignore[attr-defined]
        memory.clear()


def test_a_restart_does_not_turn_a_film_into_zeros(bench: Bench) -> None:
    """The start of the film could not be read at first, so the record calls it data."""
    bench.films = True
    plain = [t | {"kind": "data"} if t["kind"] == "video_cd" else t for t in VCD]
    disc = bench.insert(tracks=plain)
    run = bench.start(disc)
    assert bench.send(disc, 0, 1000).status_code == 204
    assert bench.marks(disc, (1000, 4500, "bad")).status_code == 204
    assert bench.put(disc, 5500, bytes(500 * SECTOR)).status_code == 204
    bench.finish(disc, run)
    assert bench.insert(tracks=VCD) == disc  # now it shows

    api_restarts(bench)
    # nobody knows how the reader sees the disc: not before it has said so again
    assert detail(bench.ask(disc, "retry")) == (409, "disc_not_in_drive")
    assert bench.poll(disc)["gone"] == [disc]
    assert bench.insert(tracks=VCD) == disc
    assert bench.poll(disc)["gone"] == []
    bench.start(disc, "retry")
    told = bench.map(disc)
    assert told["films"]
    assert told["ranges"] == [[0, 1000, "good"], [1000, 4500, "unread"], [5500, 500, "good"]]
    assert bench.put(disc, 1000, bytes(1000 * SECTOR)).status_code == 204
    assert bench.map(disc)["ranges"] == told["ranges"]


def test_a_restart_inside_a_read_keeps_a_disputed_track_out(bench: Bench, second: Bench) -> None:
    plain = [t | {"kind": "data"} if t["n"] == 2 else t for t in VCD]
    disc = bench.insert(tracks=plain)
    run = bench.start(disc)
    assert bench.send(disc, 0, 2000).status_code == 204
    bench.finish(disc, run)
    second.films = True
    assert second.insert(tracks=VCD) == disc
    second.start(disc)
    ranges = second.map(disc)["ranges"]

    api_restarts(bench)
    for _ in range(2):  # before and after the reader's next poll
        assert second.put(disc, 2000, bytes(2000 * SECTOR)).status_code == 204
        assert second.film(disc, 2000, 1000).status_code == 204
        assert second.marks(disc, (2000, 2000, "bad")).status_code == 204
        assert second.map(disc)["ranges"] == ranges
        assert second.poll(disc, "reading")["gone"] == []  # a read is not disturbed
    # the film that is not in dispute goes on
    assert second.film(disc, 4000, 1000).status_code == 204
    assert [4000, 1000, "good"] in second.map(disc)["ranges"]


def test_a_restart_inside_a_read_keeps_what_a_blind_reader_says_out(bench: Bench) -> None:
    disc = read_old(bench)
    bench.films = True
    bench.finish(disc, bench.start(disc))
    plain = [t | {"kind": "data"} if t["kind"] == "video_cd" else t for t in VCD]
    assert bench.insert(tracks=plain) == disc
    bench.start(disc)
    api_restarts(bench)
    bench.poll(disc, "reading")
    assert bench.marks(disc, (1000, 4500, "bad")).status_code == 204
    assert [1000, 4500, "unread"] in bench.map(disc)["ranges"]


@pytest.mark.parametrize("films", [True, False])
def test_an_ordinary_disc_goes_on_after_a_restart(bench: Bench, films: bool) -> None:
    bench.films = films
    disc = bench.insert()
    run = bench.start(disc)
    assert bench.send(disc, 0, 100).status_code == 204
    api_restarts(bench)
    assert bench.poll(disc, "reading")["gone"] == []
    assert bench.map(disc)["ranges"][0] == [0, 100, "good"]
    assert bench.send(disc, 100, 100).status_code == 204
    assert bench.poll(disc, "reading")["want"][0]["run"] == run
    bench.finish(disc, run, "drive_error")
    # the drive is free again: one more look at the disc, then no more
    assert [bench.poll(disc)["gone"], bench.insert(), bench.poll(disc)["gone"]] == [
        [disc],
        disc,
        [],
    ]
    bench.start(disc)
    assert bench.map(disc)["ranges"][0] == [0, 200, "good"]


def test_a_read_that_waits_survives_a_restart(bench: Bench) -> None:
    disc = bench.insert()
    run = bench.start(disc)
    api_restarts(bench)
    answer = bench.poll(disc)
    assert (answer["gone"], answer["want"][0]["run"]) == ([disc], run)
    assert bench.insert() == disc
    answer = bench.poll(disc)
    assert (answer["gone"], answer["want"][0]["run"]) == ([], run)


def test_after_a_mismatch_and_a_restart_it_is_still_the_other_disc(bench: Bench) -> None:
    disc = read_some(bench, volume_sha256=None)
    bench.start(disc)
    other = mismatch(bench, disc, volume_sha256=None)
    assert bench.poll(other)["gone"] == []
    api_restarts(bench)
    assert bench.poll(other)["gone"] == [other]
    assert bench.insert(volume_sha256=None) == other


@pytest.mark.parametrize("damaged", [False, True])
def test_a_film_that_is_left_out_has_a_reason(bench: Bench, data_dir: Path, damaged: bool) -> None:
    """The reader ends well, but it did not see the film when it began, and tells nobody. A read
    ends in any case."""
    bench.films = True
    disc = bench.insert(tracks=VCD)
    run = bench.start(disc)
    assert bench.send(disc, 0, 1000).status_code == 204
    for lba in (1000, 2500):
        assert bench.film(disc, lba, 1500).status_code == 204
    assert bench.put(disc, 5500, bytes(500 * SECTOR)).status_code == 204
    path = data_dir / "discs" / disc / "map.json"
    if damaged:
        path.write_text("{}")
    bench.finish(disc, run)
    out = bench.out(disc)
    assert (out["state"], out["last_error"]) == ("stopped", None if damaged else "films_not_read")
    if damaged:
        return
    run = bench.start(disc)
    assert bench.film(disc, 4000, 1000).status_code == 204
    assert bench.marks(disc, (5000, 500, "bad")).status_code == 204  # tried, so not left out
    bench.finish(disc, run)
    assert (bench.out(disc)["state"], bench.out(disc)["last_error"]) == ("done", None)


def test_another_disc_of_the_same_look_gets_its_own_films(bench: Bench) -> None:
    disc = read_old(bench)
    bench.films = True
    bench.start(disc)
    other = mismatch(bench, disc, tracks=VCD)
    bench.poll(other)
    assert (bench.map(other)["films"], bench.map(other)["ranges"]) == (
        True, [[0, SECTORS, "unread"]],
    )  # fmt: skip
    assert bench.film(other, 1000, 10).status_code == 204


def test_no_films_no_difference(bench: Bench, data_dir: Path) -> None:
    disc = bench.insert()
    bench.films = True
    run = bench.start(disc)
    assert not bench.map(disc)["films"]
    bench.send(disc, 0, 2048)
    bench.finish(disc, run)
    assert bench.out(disc)["films"] == "none"
    assert len(image(data_dir, disc)) == SECTORS * SECTOR
    assert "films" not in json.loads((data_dir / "discs" / disc / "info.json").read_text())


def test_encrypted_disc_cannot_be_read(bench: Bench) -> None:
    assert detail(bench.ask(bench.insert(encrypted=True))) == (409, "disc_encrypted")


def test_read_needs_the_disc_in_that_drive(bench: Bench) -> None:
    disc = bench.insert()
    bench.poll(None, "empty")
    body = {"agent_id": bench.me(), "drive": "sr0"}
    r = bench.user.post(f"/api/discs/{disc}/read", json=body)
    assert detail(r) == (409, "disc_not_in_drive")


def test_one_reader_per_disc(bench: Bench, second: Bench) -> None:
    disc = bench.insert()
    bench.start(disc)
    assert second.insert() == disc
    assert detail(second.ask(disc)) == (409, "disc_busy")
    assert second.poll(disc)["want"] == []
    assert detail(second.send(disc, 0, 1)) == (409, "disc_not_wanted")
    bench.poll(None, "empty")  # the disc is out: the read waits for it
    assert bench.out(disc)["state"] == "waiting"


def test_retry_resets_bad_only(bench: Bench) -> None:
    disc = bench.insert()
    run = bench.start(disc)
    bench.send(disc, 0, 100)
    bench.marks(disc, (100, 10, "bad"))
    bench.finish(disc, run)
    bench.finish(disc, bench.start(disc))  # an ordinary read leaves them
    assert bench.map(disc)["ranges"][1] == [100, 10, "bad"]
    bench.start(disc, "retry")
    rest = [110, SECTORS - 110, "unread"]
    assert bench.map(disc)["ranges"] == [[0, 100, "good"], [100, 10, "skipped"], rest]


def test_stop_keeps_what_was_read_and_an_old_run_cannot_end_a_new_one(bench: Bench) -> None:
    disc = bench.insert()
    old = bench.start(disc)
    bench.send(disc, 0, 100)
    assert bench.user.post(f"/api/discs/{disc}/stop").json()["state"] == "stopped"
    bench.start(disc)
    bench.finish(disc, old, "drive_error")
    assert bench.out(disc)["state"] == "reading"
    assert bench.map(disc)["ranges"][0] == [0, 100, "good"]


@pytest.mark.parametrize("outcome", ["no_medium", "drive_error"])
def test_failed_read_says_why_and_can_go_on(bench: Bench, outcome: str) -> None:
    disc = bench.insert()
    bench.finish(disc, bench.start(disc), outcome)
    out = bench.out(disc)
    assert (out["state"], out["last_error"]) == ("stopped", outcome)
    assert bench.ask(disc).json()["last_error"] is None


def test_end_of_a_read_queues_one_index_job(bench: Bench) -> None:
    disc = bench.insert()
    bench.finish(disc, bench.start(disc))
    with Session(bench.user.app.state.engine) as s:  # type: ignore[attr-defined]
        jobs = s.scalars(select(Job).where(Job.kind == "disc_index")).all()
        assert [j.payload for j in jobs] == [{"disc_id": disc}]


@pytest.mark.parametrize("path", ["", "/{disc}"])
@pytest.mark.parametrize("event", ["index ends", "read ends"])
def test_no_answer_calls_old_counts_final(bench: Bench, path: str, event: str) -> None:
    """Another process commits right after the first look at the disc or at the jobs."""
    disc = bench.insert()
    engine = bench.user.app.state.engine  # type: ignore[attr-defined]
    ended, old, new = "2026-01-01T00:00:00+00:00", {"damaged": 5}, {"damaged": 2}
    with Session(engine) as s:
        row = s.get_one(Disc, disc)
        row.counts, row.last_read_at = old, ended
        # owner "t": no dispatcher takes the job for its own
        job = Job(kind="disc_index", payload={"disc_id": disc}, status="running", owner="t")
        if event == "index ends":
            s.add(job)
        else:
            row.want = "read"
        s.commit()
        job_ids = list(s.scalars(select(Job.id)))
    done, job_id = False, job_ids[0] if job_ids else ""

    def commit(_c: Any, _cur: Any, statement: str, parameters: Any, *_: Any) -> None:
        nonlocal done
        # not the dispatcher's own look at the queue, which goes on all the time
        if done or not ("discs.counts" in statement or "disc_id" in str(parameters)):
            return
        done = True
        with Session(engine) as s:
            row = s.get_one(Disc, disc)
            if event == "index ends":
                row.counts = new
                s.get_one(Job, job_id).status = "done"
            else:
                row.want = None
                s.add(
                    Job(kind="disc_index", payload={"disc_id": disc}, status="running", owner="t")
                )
            s.commit()

    listen(engine, "after_cursor_execute", commit)
    try:
        out = bench.user.get("/api/discs" + path.format(disc=disc)).json()
    finally:
        remove(engine, "after_cursor_execute", commit)
    assert done
    out = out if path else out["discs"][0]
    final = not out["indexing"] and out["state"] not in ("reading", "waiting")
    assert not (final and out["counts"]["damaged"] == 5)


def test_delete_removes_record_files_and_folder(bench: Bench, data_dir: Path) -> None:
    disc = bench.insert()
    bench.start(disc)
    bench.send(disc, 0, 10)
    assert detail(bench.user.delete(f"/api/discs/{disc}")) == (409, "disc_busy")
    bench.user.post(f"/api/discs/{disc}/stop")
    assert bench.user.delete(f"/api/discs/{disc}").status_code == 204
    assert not (data_dir / "discs" / disc).exists()
    assert bench.user.get("/api/discs").json()["discs"] == []
    assert bench.poll(disc)["gone"] == [disc]  # it is still in the drive
    drives = bench.user.get("/api/discs").json()["agents"][1]["drives"]
    assert drives[0]["disc_id"] is None
    assert detail(bench.send(disc, 0, 1)) == (404, "disc_not_found")
    assert not (data_dir / "discs" / disc).exists()  # a late chunk brings nothing back
    again = bench.insert()
    assert again != disc
    assert bench.poll(again)["gone"] == []


def test_chunk_for_a_disc_nobody_asked_for_is_refused(bench: Bench, data_dir: Path) -> None:
    disc = bench.insert()
    assert detail(bench.send(disc, 0, 1)) == (409, "disc_not_wanted")
    assert detail(bench.marks(disc, (0, 1, "bad"))) == (409, "disc_not_wanted")
    assert not (data_dir / "discs" / disc).exists()


@pytest.mark.parametrize(
    "bad",
    [
        {"sectors": 0},
        {"sectors": 1 << 40},
        {"sector_bytes": 2352},
        {"tracks": [{"n": 1, "lba": 0, "sectors": 1, "kind": "data"}] * 256},
        {"volume_sha256": "x"},
    ],
)
def test_bad_disc_info_is_refused(bench: Bench, bad: dict[str, Any]) -> None:
    body = {"drive": "sr0", "info": info(**bad)}
    assert bench.agent.post("/api/agent/discs", json=body).status_code == 422


def test_one_damaged_map_does_not_hide_the_other_discs(bench: Bench, data_dir: Path) -> None:
    disc = bench.insert()
    bench.finish(disc, bench.start(disc))
    disc_store.save_map(data_dir, disc, SectorMap(SECTORS))
    (data_dir / "discs" / disc / "map.json").write_text("{")
    bench.insert(volume_sha256=None)
    assert len(bench.user.get("/api/discs").json()["discs"]) == 2
    assert bench.user.delete(f"/api/discs/{disc}").status_code == 204


def test_list_shape(bench: Bench) -> None:
    kinds = ("data", "audio", "video_cd")
    disc = bench.insert(tracks=[{"n": 1, "lba": 0, "sectors": 9, "kind": k} for k in kinds])
    out = bench.user.get("/api/discs").json()
    assert set(out) == {"agents", "discs", "free_bytes", "images_bytes"}
    assert out["agents"][1]["drives"][0]["disc_id"] == disc
    d = out["discs"][0]
    assert set(d) == {
        "id", "label", "media", "bytes", "good_bytes", "bad_bytes", "state", "last_error",
        "last_read_at", "strip", "progress", "image_bytes", "skipped_tracks", "films", "counts",
        "warnings", "indexing",
    }  # fmt: skip
    assert (d["skipped_tracks"], d["films"], d["strip"]) == (1, "missing", ["unread"] * 200)
    assert d["counts"] == {"photo": 0, "video": 0, "other": 0, "damaged": 0, "lost": 0}
