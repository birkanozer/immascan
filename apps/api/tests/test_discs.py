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
from immascan_api import disc_store, discs
from immascan_api.disc_store import SECTOR, SectorMap
from immascan_api.main import create_app
from immascan_api.models import Disc, Job
from sqlalchemy import select
from sqlalchemy.event import listen, remove
from sqlalchemy.orm import Session

pytestmark = pytest.mark.usefixtures("ripper")  # every end of a read queues an index job
SECTORS = 6000
PIXELS = os.urandom(SECTORS * SECTOR)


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
    bench.start(first)
    assert ask_other(first).json()["disc_id"] == other
    assert ask_other(other).json()["disc_id"] not in (first, other)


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
    assert bench.out(disc)["skipped_tracks"] == 1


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
        "last_read_at", "strip", "progress", "image_bytes", "skipped_tracks", "counts", "warnings",
        "indexing",
    }  # fmt: skip
    assert (d["skipped_tracks"], d["strip"]) == (2, ["unread"] * 200)
    assert d["counts"] == {"photo": 0, "video": 0, "other": 0, "damaged": 0, "lost": 0}
