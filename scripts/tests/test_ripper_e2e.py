"""The disc reader's whole path: the real API and the real `immascan-ripper`, with a disc image in
place of a drive. The API is killed in the middle of the read. Outside the gate; run it with

    scripts/cargo.sh build --release -p immascan-ripper --features test-drive \
        --target x86_64-unknown-linux-musl
    c=~/.cache/immascan PATH=$c/exiftool:$PATH PERL5LIB=$c/exiftool    # scripts/dev_exiftool.sh
    IMMASCAN_TEST_RIPPER=target/x86_64-unknown-linux-musl/release/immascan-ripper \
        IMMASCAN_FFMPEG_DIR=$(ls -d $c/ffmpeg/*/ | tail -1) PATH=$PATH PERL5LIB=$PERL5LIB \
        uv run pytest scripts/tests/test_ripper_e2e.py    # scripts/dev_ffmpeg.sh
"""

import json
import lzma
import os
import random
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

import pytest
from smoke import PASSWORD, Api

RIPPER = os.environ.get("IMMASCAN_TEST_RIPPER", "")
pytestmark = pytest.mark.skipif(not RIPPER, reason="needs IMMASCAN_TEST_RIPPER (see the docstring)")
FFMPEG = os.environ.get("IMMASCAN_FFMPEG_DIR", "")
SECTOR, FILM = 2048, 2324
CLIPS = Path(__file__).resolve().parents[2] / "apps/api/tests/clips"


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
        self.exports = folder / "exports"
        self.data.mkdir()
        self.exports.mkdir()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.api = Api(f"http://127.0.0.1:{self.port}")
        self.start()

    def start(self) -> None:
        cmd = [sys.executable, "-m", "uvicorn", "immascan_api.main:app", "--port", str(self.port)]
        env = os.environ | {
            "IMMASCAN_DATA": str(self.data),
            "IMMASCAN_EXPORT_ROOT": str(self.exports),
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


@contextmanager
def reader_of(server: Server, disc: Path) -> Iterator[tuple[subprocess.Popen[bytes], Path]]:
    """The paired disc reader with this image in its drive, and its log. Sets the server up."""
    # another build ignores the image and reads the disc in this computer's drive
    test_drive = b"IMMASCAN_RIPPER_TEST_IMAGE" in Path(RIPPER).read_bytes()
    assert test_drive, "build it with --features test-drive"
    api, folder = server.api, disc.parent
    api.call("POST", "/api/setup", {"password": PASSWORD})
    api.call("POST", "/api/login", {"password": PASSWORD})
    env = os.environ | {
        "XDG_CONFIG_HOME": str(folder / "config"),
        "IMMASCAN_RIPPER_TEST_IMAGE": str(disc),
    }
    code = api.call("POST", "/api/agents/code")["code"]
    pair = [RIPPER, "pair", f"127.0.0.1:{server.port}", code]
    subprocess.run(pair, env=env, check=True, capture_output=True)
    log = folder / "ripper.log"
    with log.open("wb") as out:
        ripper = subprocess.Popen([RIPPER, "run"], env=env, stdout=out, stderr=out)
    try:
        yield ripper, log
    finally:
        ripper.kill()
        ripper.wait()


def test_read_survives_a_killed_server(server: Server, tmp_path: Path) -> None:
    api = server.api
    rng = random.Random(35)
    photo = rng.randbytes(300_001)
    disc = tmp_path / "disc.iso"
    source = iso({"FILM.MPG": rng.randbytes(150 << 20), "PHOTO.JPG": photo})
    disc.write_bytes(source)

    with reader_of(server, disc) as (ripper, log):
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
    key = json.loads((tmp_path / "config/immascan-ripper/config.json").read_text())["key"]
    assert key not in log.read_text() + server.log.read_text()


def packets(film: Path) -> str:
    """Hashes of picture and sound as they are stored."""
    cmd = [f"{FFMPEG}/ffmpeg", "-v", "error", "-i", str(film), "-map", "0:v", "-map", "0:a"]
    cmd += ["-c", "copy", "-f", "streamhash", "-hash", "md5", "-"]
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout


@pytest.mark.skipif(not FFMPEG, reason="needs IMMASCAN_FFMPEG_DIR (see the docstring)")
def test_films_of_a_video_cd(server: Server, tmp_path: Path) -> None:
    """Read with a gap, completed, exported, and read again after a version without films."""
    api = server.api
    disc = tmp_path / "disc.iso"
    source = iso({"NOTE.TXT": random.Random(40).randbytes(300_001)})
    disc.write_bytes(source)
    clip = lzma.decompress((CLIPS / "vcd.mpg.xz").read_bytes())
    film = clip[FILM:]  # its first sector is without a sequence header
    empty = bytes(FILM - 32) + b"U" * 32
    disc.with_suffix(".films").write_bytes(empty * 30 + clip + empty * 30)
    disc.with_suffix(".bad").write_text("130 131 132")
    data = len(source) // SECTOR
    sectors = data + 60 + len(clip) // FILM

    with reader_of(server, disc):
        reader, drive = wait("the disc", lambda: ready(api))
        disc_id = drive["disc_id"]
        folder = server.data / "discs" / disc_id
        body = {"agent_id": reader["id"], "drive": drive["id"]}

        def done() -> Any:
            d = api.call("GET", f"/api/discs/{disc_id}")
            return d if d["state"] == "done" and not d["indexing"] else None

        def photos() -> Any:
            p = api.call("GET", f"/api/discs/{disc_id}/photos")
            busy = p["checking"] or (p["import"] or {}).get("status") == "running"
            return None if busy else p

        def finished() -> Any:
            return p if (p := photos()) and p["finished"] else None

        def read(how: str) -> dict[str, Any]:
            """The film's row in the list of files."""

            def begun() -> bool:
                try:
                    api.call("POST", f"/api/discs/{disc_id}/{how}", body)
                except HTTPError as e:  # after a restart the reader first describes its disc again
                    assert e.code == 409
                    return False
                return True

            wait("the reader", begun)
            result = wait("the end of the read", done)
            assert (result["films"], result["last_error"]) == ("taken", None)
            assert result["warnings"] == []
            files = api.call("GET", f"/api/discs/{disc_id}/files")["items"]
            assert [f["path"] for f in files] == ["NOTE.TXT", "video-cd/track_02.mpg"]
            assert (folder / "image.bin").read_bytes()[: len(source)] == source
            return dict(files[1])

        def content(file: dict[str, Any]) -> bytes:
            with api.opener.open(f"{api.base}/api/discs/{disc_id}/files/{file['id']}") as answer:
                return bytes(answer.read())

        row = read("read")
        at = (130 - 31) * FILM
        assert content(row) == film[:at] + bytes(3 * FILM) + film[at + 3 * FILM :]
        assert (row["size"], row["damaged_bytes"]) == (len(film), 3 * FILM)
        wait("the check", photos)
        api.call("POST", f"/api/discs/{disc_id}/photos", {"accept": True})
        got = wait("the import", photos)
        assert (got["import"]["videos_added"], got["videos"]["partly"]) == (1, 0), got
        [video] = api.call("GET", f"/api/photos?disc={disc_id}")["items"]

        # the whole film takes the place of the damaged one by itself
        disc.with_suffix(".bad").unlink()
        row = read("retry")
        assert (content(row) == film, row["damaged_bytes"]) == (True, 0)
        wait("the better film", lambda: (photos() or {"videos": {}})["videos"].get("known"))
        [now] = api.call("GET", f"/api/photos?disc={disc_id}")["items"]
        assert (now["id"], now["status"]) == (video["id"], "ready")

        target = {"kind": "folder", "name": "Folder", "config": {"path": "."}}
        target_id = api.call("POST", "/api/targets", target)["id"]
        job = {"photo_ids": [video["id"]], "target_id": target_id}
        api.job(api.call("POST", "/api/exports", job)["job_id"])
        [sent] = [f for f in server.exports.rglob("*") if f.is_file()]
        assert sent.suffix == ".mp4"
        whole = tmp_path / "film.mpg"
        whole.write_bytes(clip)
        assert packets(sent) == packets(whole)
        wait("the delete offer", finished)

        # what v1.31.0 left of such a disc: zeros for the film, all marked good
        server.kill()
        image = (folder / "image.bin").read_bytes()
        ranges = json.loads((folder / "map.json").read_text())["ranges"]
        assert ranges == [[0, sectors, "good"]]
        os.truncate(folder / "image.bin", sectors * SECTOR)
        info = json.loads((folder / "info.json").read_text())
        assert info.pop("films") is True
        (folder / "info.json").write_text(json.dumps(info))
        with sqlite3.connect(server.data / "immascan.db") as db:
            db.execute("UPDATE discs SET info = ? WHERE id = ?", (json.dumps(info), disc_id))
        db.close()
        server.start()
        assert api.call("GET", f"/api/discs/{disc_id}")["films"] == "missing"
        assert not api.call("GET", f"/api/discs/{disc_id}/photos")["finished"]
        row = read("read")
        assert content(row) == film
        assert (folder / "image.bin").read_bytes() == image
        assert json.loads((folder / "map.json").read_text())["ranges"] == ranges
        got = wait("the delete offer", finished)
        assert (got["videos"]["known"], got["videos"]["new"]) == (1, 0)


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
