"""The real `immascan-ripper run` in a virtual machine with an emulated CD drive, against the real
API of this checkout: insert, read, stop, resume, damaged sectors, files, eject, another disc.
Prints VMTEST AGENT PASS. Outside the gate; needs Docker, and /dev/kvm to be quick.

    uv run python apps/ripper/vmtest/agent.py
"""

import hashlib
import json
import os
import random
import socket
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
TARGET = "x86_64-unknown-linux-musl"
OUT = Path(os.environ.get("CARGO_TARGET_DIR", REPO / "target")) / TARGET / "release"
os.environ["IMMASCAN_TEST_RIPPER"] = str(OUT / "immascan-ripper")
sys.path[:0] = [str(REPO / "scripts"), str(REPO / "scripts/tests")]

from smoke import PASSWORD, Api  # noqa: E402
from test_ripper_e2e import SECTOR, Server, wait  # noqa: E402

IMAGE = "immascan-vmtest"
BAD = [*range(1000, 1010), 8000]
START = """
set -eu
cp -r /vm/root /tmp/root && cp /bench/init /tmp/root/init
cp /ripper /tmp/root/bin/immascan-ripper
chmod 755 /tmp/root/init /tmp/root/bin/immascan-ripper
(cd /tmp/root && find . | cpio -o -H newc --quiet) >/tmp/initrd
exec qemu-system-x86_64 -accel kvm -accel tcg -m 1024 -display none -no-reboot \
    -serial file:/work/serial -monitor unix:/work/monitor,server,nowait \
    -kernel /vm/kernel -initrd /tmp/initrd \
    -append "console=ttyS0 quiet panic=-1 address=$ADDRESS code=$CODE" \
    -netdev user,id=net -device virtio-net-pci,netdev=net,romfile= \
    -drive if=none,id=cd,media=cdrom,readonly=on,throttling.bps-read=8000000 -device ide-cd,drive=cd
"""


def make_iso(work: Path, name: str, files: dict[str, bytes]) -> bytes:
    folder = work / name
    folder.mkdir()
    for file, data in files.items():
        (folder / file).write_bytes(data)
    cmd = ["genisoimage", "-quiet", "-J", "-R", "-V", name, "-o", f"/work/{name}.iso"]
    docker("--rm", "-v", f"{work}:/work", IMAGE, *cmd, f"/work/{name}")
    return (work / f"{name}.iso").read_bytes()


def docker(*args: str) -> None:
    subprocess.run(["docker", "run", "-u", f"{os.getuid()}:{os.getgid()}", *args], check=True)


def monitor(work: Path, command: str) -> None:
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(10)
        s.connect(str(work / "monitor"))
        text = b""
        for send in (command, None):
            while not text.endswith(b"(qemu) "):
                text += s.recv(4096)
            if send:
                text = b""
                s.sendall(send.encode() + b"\n")
    if b"rror" in text or b"nvalid" in text:
        raise SystemExit(f"monitor: {command}: {text.decode()}")


def drive(api: Api) -> tuple[str, dict[str, Any]] | None:
    for agent in api.call("GET", "/api/discs")["agents"]:
        if not agent["builtin"] and agent["online"] and agent["drives"]:
            return agent["id"], agent["drives"][0]
    return None


def in_state(api: Api, state: str) -> dict[str, Any] | None:
    found = drive(api)
    return found[1] if found and found[1]["state"] == state else None


def with_disc(api: Api) -> dict[str, Any] | None:
    d = in_state(api, "ready")
    return d if d and d["disc_id"] else None


def disc(api: Api, disc_id: str) -> dict[str, Any]:
    result: dict[str, Any] = api.call("GET", f"/api/discs/{disc_id}")
    return result


def finished(api: Api, disc_id: str) -> dict[str, Any] | None:
    d = disc(api, disc_id)
    return d if d["state"] in ("done", "stopped") and not d["indexing"] else None


def check(server: Server, work: Path, first: bytes, second: bytes, photo: bytes) -> None:
    api = server.api
    empty = wait("the empty drive", lambda: in_state(api, "empty"))
    print("drive:", empty)
    assert api.call("GET", "/api/discs")["discs"] == []

    monitor(work, "change cd blkdebug:/work/damaged.conf:/work/FIRST.iso raw")
    d = wait("the first disc", lambda: with_disc(api))
    disc_id, sectors = d["disc_id"], len(first) // SECTOR
    [listed] = api.call("GET", "/api/discs")["discs"]
    assert (listed["id"], listed["label"], listed["media"]) == (disc_id, "FIRST", "cd"), listed
    assert (listed["bytes"], listed["state"]) == (len(first), "new"), listed

    agent_id, _ = drive(api) or ("", {})
    read = {"agent_id": agent_id, "drive": d["id"]}
    api.call("POST", f"/api/discs/{disc_id}/read", read)
    wait("the first sectors", lambda: disc(api, disc_id)["good_bytes"])
    api.call("POST", f"/api/discs/{disc_id}/stop")
    wait("the stopped drive", lambda: with_disc(api))
    stopped = disc(api, disc_id)
    print("stopped:", {k: stopped[k] for k in ("state", "good_bytes", "bad_bytes", "last_error")})
    assert 0 < stopped["good_bytes"] < len(first), "the stop must land in the middle of the read"
    assert (stopped["state"], stopped["last_error"]) == ("stopped", None)

    api.call("POST", f"/api/discs/{disc_id}/read", read)
    done = wait("the end of the read", lambda: finished(api, disc_id))
    print(
        "done:", {k: done[k] for k in ("state", "good_bytes", "bad_bytes", "last_error", "counts")}
    )
    assert (done["state"], done["last_error"]) == ("done", None), done
    folder = server.data / "discs" / disc_id
    ranges = json.loads((folder / "map.json").read_text())["ranges"]
    assert ranges == [
        [0, 1000, "good"],
        [1000, 10, "bad"],
        [1010, 6990, "good"],
        [8000, 1, "bad"],
        [8001, sectors - 8001, "good"],
    ], ranges
    expected = bytearray(first)
    for s in BAD:
        expected[s * SECTOR : (s + 1) * SECTOR] = bytes(SECTOR)
    assert (folder / "image.bin").read_bytes() == expected

    # asked again: `counts` can be the ones of the index before for a moment
    wait("the new counts", lambda: disc(api, disc_id)["counts"]["damaged"] == 2, 10)
    files = {f["path"]: f for f in api.call("GET", f"/api/discs/{disc_id}/files")["items"]}
    assert files.keys() == {f"photo {i}.jpg" for i in range(1, 6)}, files
    assert sum(f["damaged_bytes"] for f in files.values()) == len(BAD) * SECTOR, files
    whole = files["photo 5.jpg"]
    assert whole["damaged_bytes"] == 0
    with api.opener.open(f"{api.base}/api/discs/{disc_id}/files/{whole['id']}") as answer:
        assert hashlib.sha256(answer.read()).digest() == hashlib.sha256(photo).digest()

    monitor(work, "eject -f cd")
    wait("the empty drive", lambda: in_state(api, "empty"))
    monitor(work, "change cd /work/SECOND.iso raw")
    other = wait("the second disc", lambda: with_disc(api))["disc_id"]
    assert other != disc_id
    api.call("POST", f"/api/discs/{other}/read", read)
    result = wait("the second disc's end", lambda: finished(api, other))
    assert (result["state"], result["label"], result["bad_bytes"]) == ("done", "SECOND", 0), result
    assert (server.data / "discs" / other / "image.bin").read_bytes() == second
    assert (folder / "image.bin").read_bytes() == expected
    assert {d["id"] for d in api.call("GET", "/api/discs")["discs"]} == {disc_id, other}

    # changed within one tick, the notice taken by the kernel or not: known again, not mixed up
    monitor(work, "change cd /work/FIRST.iso raw")

    def back() -> bool:
        d = with_disc(api)
        return d is not None and d["disc_id"] == disc_id

    wait("the first disc again", back, 30)


def main() -> None:
    build = ["build", "--release", "-p", "immascan-ripper", "--target", TARGET]
    subprocess.run([REPO / "scripts/cargo.sh", *build], check=True)
    dockerfile = (HERE / "Dockerfile").read_bytes()
    subprocess.run(["docker", "build", "-q", "-t", IMAGE, "-"], input=dockerfile, check=True)
    rng = random.Random(35)
    name = f"immascan-vmtest-{uuid.uuid4().hex[:8]}"
    with tempfile.TemporaryDirectory(prefix="immascan-vmtest-") as folder:
        work = Path(folder)
        photos = {f"photo {i}.jpg": rng.randbytes(12_000_001) for i in range(1, 6)}
        first = make_iso(work, "FIRST", photos)
        second = make_iso(work, "SECOND", {"other.jpg": rng.randbytes(3_000_000)})
        inject = '[inject-error]\nevent = "read_aio"\nerrno = "5"\nsector = "{}"\n\n'
        parts = (inject.format(s * 4 + part) for s in BAD for part in range(4))
        (work / "damaged.conf").write_text("".join(parts))  # blkdebug counts in 512 bytes

        server = Server(work)
        serial = work / "serial"
        try:
            server.api.call("POST", "/api/setup", {"password": PASSWORD})
            server.api.call("POST", "/api/login", {"password": PASSWORD})
            code = server.api.call("POST", "/api/agents/code")["code"]
            kvm = Path("/dev/kvm")
            fast = ["--device", kvm, "--group-add", kvm.stat().st_gid] if kvm.exists() else []
            # QEMU's address for the machine it runs on
            address = f"10.0.2.2:{server.port}"  # leak-scan: allow
            args = ["-d", "--rm", "--init", "--name", name, "--network", "host", *fast]
            args += ["-e", f"ADDRESS={address}", "-e", f"CODE={code}", "-v", f"{work}:/work"]
            args += ["-v", f"{HERE}:/bench:ro", "-v", f"{OUT / 'immascan-ripper'}:/ripper:ro"]
            docker(*map(str, args), IMAGE, "bash", "-c", START)
            check(server, work, first, second, photos["photo 5.jpg"])
            text = serial.read_text()
            assert "uid=10001" in text and "24(cdrom)" in text
            assert "CapEff:\t0000000000000000" in text
        except BaseException:
            print(server.log.read_text()[-3000:], file=sys.stderr)
            subprocess.run(["docker", "logs", name])
            raise
        finally:
            if serial.exists():
                print("--- the virtual machine:\n" + serial.read_text())
            subprocess.run(["docker", "rm", "-f", name], capture_output=True)
            server.kill()
    print("VMTEST AGENT PASS")


if __name__ == "__main__":
    main()
