"""The disc reader's whole path: the real API and the real `immascan-ripper`, with a disc image in
place of a drive. The API is killed in the middle of the read. Outside the gate; run it with

    scripts/cargo.sh build --release -p immascan-ripper --features test-drive \
        --target x86_64-unknown-linux-musl
    IMMASCAN_TEST_RIPPER=target/x86_64-unknown-linux-musl/release/immascan-ripper \
        uv run pytest scripts/tests/test_ripper_e2e.py
"""

import json
import os
import random
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from smoke import PASSWORD, Api

RIPPER = os.environ.get("IMMASCAN_TEST_RIPPER", "")
pytestmark = pytest.mark.skipif(not RIPPER, reason="needs IMMASCAN_TEST_RIPPER (see the docstring)")
SECTOR = 2048


def iso(files: dict[str, bytes]) -> bytes:
    """A minimal ISO 9660 disc: volume descriptor, terminator, root directory, the files."""

    def both(n: int, size: int) -> bytes:
        return n.to_bytes(size, "little") + n.to_bytes(size, "big")

    def record(name: bytes, lba: int, size: int, flags: int) -> bytes:
        pad = b"\0" * (1 - len(name) % 2)
        date = bytes([106, 7, 1, 12, 0, 0, 0])
        body = both(lba, 4) + both(size, 4) + date + bytes([flags, 0, 0]) + both(1, 2)
        body += bytes([len(name)]) + name + pad
        return bytes([len(body) + 2, 0]) + body

    lba, entries, content = 19, b"", b""
    for name, data in files.items():
        entries += record(f"{name};1".encode(), lba, len(data), 0)
        content += data + b"\0" * (-len(data) % SECTOR)
        lba = 19 + len(content) // SECTOR
    root = record(b"\0", 18, SECTOR, 2)
    pvd = b"\1CD001\1\0" + b" " * 32 + b"E2E".ljust(32) + b"\0" * 8 + both(lba, 4) + b"\0" * 32
    pvd += both(1, 2) + both(1, 2) + both(SECTOR, 2) + both(10, 4) + b"\0" * 16 + root
    sectors = [b""] * 16 + [pvd, b"\xffCD001\1", root + record(b"\1", 18, SECTOR, 2) + entries]
    return b"".join(s.ljust(SECTOR, b"\0") for s in sectors) + content


def wait[T](what: str, check: Callable[[], T | None], timeout: float = 180) -> T:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if got := check():
            return got
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


class Server:
    """The API as a process of its own that can be killed."""

    def __init__(self, folder: Path) -> None:
        self.data, self.log = folder / "data", folder / "api.log"
        self.data.mkdir()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.api = Api(f"http://127.0.0.1:{self.port}")
        self.start()

    def start(self) -> None:
        cmd = [sys.executable, "-m", "uvicorn", "immascan_api.main:app", "--port", str(self.port)]
        env = os.environ | {
            "IMMASCAN_DATA": str(self.data),
            "IMMASCAN_RIPPER_BIN": str(Path(RIPPER).resolve()),
            "IMMASCAN_MODEL_RUNNER": "",
        }
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(cmd, env=env, stdout=log, stderr=log)

        def up() -> bool:
            assert self.process.poll() is None, self.log.read_text()
            try:
                self.api.call("GET", "/api/health")
            except OSError:
                return False
            return True

        wait("the API", up)

    def kill(self) -> None:
        self.process.kill()
        self.process.wait()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    server = Server(tmp_path)
    yield server
    server.kill()


def test_read_survives_a_killed_server(server: Server, tmp_path: Path) -> None:
    api = server.api
    api.call("POST", "/api/setup", {"password": PASSWORD})
    api.call("POST", "/api/login", {"password": PASSWORD})
    rng = random.Random(35)
    photo = rng.randbytes(300_001)
    disc = tmp_path / "disc.iso"
    source = iso({"FILM.MPG": rng.randbytes(150 << 20), "PHOTO.JPG": photo})
    disc.write_bytes(source)

    env = os.environ | {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "IMMASCAN_RIPPER_TEST_IMAGE": str(disc),
    }
    code = api.call("POST", "/api/agents/code")["code"]
    pair = [RIPPER, "pair", f"127.0.0.1:{server.port}", code]
    subprocess.run(pair, env=env, check=True, capture_output=True)
    log = tmp_path / "ripper.log"
    with log.open("wb") as out:
        ripper = subprocess.Popen([RIPPER, "run"], env=env, stdout=out, stderr=out)
    try:
        reader, drive = wait("the disc", lambda: ready(api))
        disc_id = drive["disc_id"]
        body = {"agent_id": reader["id"], "drive": drive["id"]}
        api.call("POST", f"/api/discs/{disc_id}/read", body)

        folder = server.data / "discs" / disc_id
        wait("the first sectors", lambda: api.call("GET", f"/api/discs/{disc_id}")["good_bytes"])

        # stopped and read on: no error, and the chunk in hand is not lost
        api.call("POST", f"/api/discs/{disc_id}/stop")
        wait("the reader to stop", lambda: "Test image: stopped" in log.read_text())
        stopped = api.call("GET", f"/api/discs/{disc_id}")
        assert (stopped["state"], stopped["last_error"]) == ("stopped", None)
        assert "disc_not_wanted" not in log.read_text()
        api.call("POST", f"/api/discs/{disc_id}/read", body)
        before = stopped["good_bytes"]
        wait(
            "more sectors",
            lambda: api.call("GET", f"/api/discs/{disc_id}")["good_bytes"] > before,
        )
        server.kill()
        good = good_sectors(folder)
        assert 0 < good < len(source) // SECTOR, "the kill must land in the middle of the read"
        time.sleep(1.5)  # long enough for the reader to notice
        assert good_sectors(folder) == good
        server.start()

        def done() -> Any:
            d = api.call("GET", f"/api/discs/{disc_id}")
            return d if d["state"] == "done" and not d["indexing"] else None

        result = wait("the end of the read", done)
        assert (result["good_bytes"], result["bad_bytes"]) == (len(source), 0)
        assert result["last_error"] is None
        assert (folder / "image.bin").read_bytes() == source

        files = {f["path"]: f for f in api.call("GET", f"/api/discs/{disc_id}/files")["items"]}
        assert files.keys() == {"FILM.MPG", "PHOTO.JPG"}
        path = f"/api/discs/{disc_id}/files/{files['PHOTO.JPG']['id']}"
        with api.opener.open(api.base + path) as answer:
            assert answer.read() == photo

        # deleted while it is in the drive: the same disc comes back as a new, unread one
        api.call("DELETE", f"/api/discs/{disc_id}")
        _, drive = wait("the disc again", lambda: ready(api))
        assert drive["disc_id"] != disc_id

        # removed: the reader says so once and stays quiet
        api.call("DELETE", f"/api/agents/{reader['id']}")
        wait("the reader's word", lambda: "removed there" in log.read_text())
        calls = server.log.read_text().count("/api/agent/")
        time.sleep(3)
        assert ripper.poll() is None
        assert server.log.read_text().count("/api/agent/") == calls
    finally:
        ripper.kill()
        ripper.wait()
    key = json.loads((tmp_path / "config/immascan-ripper/config.json").read_text())["key"]
    assert key not in log.read_text() + server.log.read_text()


def ready(api: Api) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The paired reader and its drive, once the server knows the disc in it."""
    for reader in api.call("GET", "/api/agents")["items"]:
        for drive in reader["drives"]:
            if drive["disc_id"]:
                return reader, drive
    return None


def good_sectors(folder: Path) -> int:
    ranges = json.loads((folder / "map.json").read_text())["ranges"]
    return sum(count for _, count, state in ranges if state == "good")
