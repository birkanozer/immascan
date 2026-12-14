"""The driver preparation script with synthetic debs and tarballs (never real Epson files)."""

import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest
from immascan_api import drivers_prepare as prep

LIB = "usr/lib/x86_64-linux-gnu/epsonscan2"
needs_dpkg = pytest.mark.skipif(not shutil.which("dpkg-deb"), reason="needs dpkg-deb")


def deb(tmp: Path, name: str, files: dict[str, bytes]) -> Path:
    root = tmp / f"{name}-root"
    (root / "DEBIAN").mkdir(parents=True)
    (root / "DEBIAN" / "control").write_text(
        f"Package: {name}\nVersion: 1.0\nArchitecture: amd64\nMaintainer: x\nDescription: x\n"
    )
    (root / "DEBIAN" / "postinst").write_text("#!/bin/sh\ntouch /tmp/postinst-ran\n")
    (root / "DEBIAN" / "postinst").chmod(0o755)
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    out = tmp / f"{name}.deb"
    subprocess.run(["dpkg-deb", "--build", "--root-owner-group", root, out], check=True,
                   capture_output=True)  # fmt: skip
    return out


def tarball(tmp: Path, name: str, members: dict[str, bytes]) -> Path:
    out = tmp / name
    with tarfile.open(out, "w:gz") as tar:
        for rel, data in members.items():
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out


def install(data: Path, tmp: Path, path: Path, kind: str, arch: str, version: str = "9.9") -> str:
    """Put `path` into drivers/files/ under its sha256 and on the allowlist."""
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    files = data / "drivers" / "files"
    files.mkdir(parents=True, exist_ok=True)
    shutil.copy(path, files / sha)
    allow = tmp / "allow.json"
    entries = json.loads(allow.read_text())
    entries["files"].append({"brand": "epson", "product": "Epson Scan 2", "name": path.name,
                             "version": version, "arch": arch, "kind": kind, "sha256": sha,
                             "size": path.stat().st_size})  # fmt: skip
    allow.write_text(json.dumps(entries))
    return sha


@pytest.fixture
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(prep, "ALLOWLIST", tmp_path / "allow.json")
    (tmp_path / "allow.json").write_text('{"models": {}, "releases": {}, "files": []}')
    return tmp_path / "data"


def run_prep(data: Path, machine: str, image: str = "dev") -> str:
    return prep.prepare(data / "drivers" / "files", data / "out", machine, image)


def manifest(data: Path) -> dict[str, Any]:
    out: dict[str, Any] = json.loads((data / "out/epsonscan2/manifest.json").read_text())
    return out


def listing(data: Path, tree: str) -> list[str]:
    return sorted(p.name for p in (data / "out/epsonscan2" / tree).iterdir())


def test_nothing_to_do_still_creates_the_mount_folders(data: Path) -> None:
    assert run_prep(data, "x86_64") == "nothing to do"
    assert listing(data, "lib") == listing(data, "share") == listing(data, "libexec") == []
    assert manifest(data)["status"] == "absent"
    assert run_prep(data, "x86_64") == "nothing to do"


@needs_dpkg
def test_bundle_core_then_plugin_after_licence_then_removal(data: Path, tmp_path: Path) -> None:
    core = deb(tmp_path, "epsonscan2", {f"{LIB}/libsane-epsonscan2.so": b"so", "etc/x": b"x"})
    plugin = deb(tmp_path, "plugin", {
        f"{LIB}/non-free-exec/es2netif": b"n",
        "usr/share/epsonscan2/fw.bin": b"fw",
        "usr/libexec/epsonscan2-ocr/ocr-engine-getrotate": b"o",
    })  # fmt: skip
    bundle = tarball(tmp_path, "bundle.tar.gz", {
        "b/core/epsonscan2.deb": core.read_bytes(), "b/plugins/plugin.deb": plugin.read_bytes(),
        "b/install.sh": b"#!/bin/sh\n",
    })  # fmt: skip
    run_prep(data, "x86_64")  # first start, no files yet: creates the folders
    sha = install(data, tmp_path, bundle, "bundle", "amd64")

    assert run_prep(data, "x86_64") == "prepared 9.9 (amd64)"  # licence missing: core only
    assert listing(data, "lib") == ["libsane-epsonscan2.so"] and listing(data, "share") == []
    assert manifest(data) | {"prepared_at": None} == {
        "inputs": [sha], "licence": False, "arch": "amd64", "status": "prepared",
        "plugin": False, "version": "9.9", "prepared_at": None, "image": "dev", "retry": None,
        "unused": [],
    }  # fmt: skip
    assert run_prep(data, "x86_64") == "nothing to do"
    assert not Path("/tmp/postinst-ran").exists()  # package scripts never run

    (data / "drivers/files" / prep.LICENCE).touch()
    assert run_prep(data, "x86_64") == "prepared 9.9 (amd64)"
    assert listing(data, "lib") == ["libsane-epsonscan2.so", "non-free-exec"]
    assert listing(data, "share") == ["fw.bin"] and listing(data, "libexec") == [
        "ocr-engine-getrotate"
    ]
    assert manifest(data)["plugin"] is True
    assert not (data / "out/epsonscan2/.stage").exists()

    (data / "drivers/files" / sha).unlink()
    assert run_prep(data, "x86_64") == "removed"
    assert listing(data, "lib") == listing(data, "share") == []
    assert manifest(data)["status"] == "absent"


@needs_dpkg
def test_tampered_file_fails_cleanly_and_is_retried(data: Path, tmp_path: Path) -> None:
    core = deb(tmp_path, "epsonscan2", {f"{LIB}/libsane-epsonscan2.so": b"so"})
    bundle = tarball(tmp_path, "bundle.tar.gz", {"b/core/epsonscan2.deb": core.read_bytes()})
    sha = install(data, tmp_path, bundle, "bundle", "amd64")
    good = (data / "drivers/files" / sha).read_bytes()
    (data / "drivers/files" / sha).write_bytes(bytes(len(good)))  # same size: the hash catches it
    assert run_prep(data, "x86_64") == "failed, see prepare.log"
    assert manifest(data)["status"] == "failed" and listing(data, "lib") == []
    assert manifest(data)["kept"] is None  # there was no driver to keep
    assert "checksum mismatch" in (data / "out/epsonscan2/prepare.log").read_text()
    (data / "drivers/files" / sha).write_bytes(good)
    assert run_prep(data, "x86_64") == "nothing to do"  # no automatic retry of the same inputs
    assert manifest(data)["status"] == "failed"
    (data / "drivers/files" / prep.RETRY).write_text("2026-12-10T20:00:00+00:00")  # the button
    assert run_prep(data, "x86_64") == "prepared 9.9 (amd64)"
    assert run_prep(data, "x86_64") == "nothing to do"
    assert run_prep(data, "x86_64", image="1.2.0") == "prepared 9.9 (amd64)"  # a new image


@needs_dpkg
def test_newest_release_wins_and_is_not_overlaid(data: Path, tmp_path: Path) -> None:
    for version in ("6.7.10.0", "6.7.9.0"):  # numeric order: a string compare picks 6.7.9
        core = deb(tmp_path, f"core-{version}", {
            f"{LIB}/libsane-epsonscan2.so": version.encode(), f"{LIB}/only-{version}": b"x",
        })  # fmt: skip
        bundle = tarball(tmp_path, f"b-{version}.tar.gz", {"b/core/c.deb": core.read_bytes()})
        install(data, tmp_path, bundle, "bundle", "amd64", version)
    assert run_prep(data, "x86_64") == "prepared 6.7.10.0 (amd64)"
    assert listing(data, "lib") == ["libsane-epsonscan2.so", "only-6.7.10.0"]
    assert manifest(data)["version"] == "6.7.10.0"


@needs_dpkg
def test_inner_core_and_plugin_debs_on_their_own(data: Path, tmp_path: Path) -> None:
    core = deb(tmp_path, "epsonscan2", {f"{LIB}/libsane-epsonscan2.so": b"so"})
    plugin = deb(tmp_path, "plugin", {"usr/share/epsonscan2/fw.bin": b"fw"})
    old_plugin = deb(tmp_path, "old-plugin", {"usr/share/epsonscan2/old.bin": b"fw"})
    install(data, tmp_path, plugin, "plugin", "amd64", "2.0")
    assert run_prep(data, "x86_64") == "no driver file for amd64"  # a plugin alone is no driver
    install(data, tmp_path, core, "core", "amd64", "2.0")
    install(data, tmp_path, old_plugin, "plugin", "amd64", "1.0")  # another release: unused
    assert run_prep(data, "x86_64") == "prepared 2.0 (amd64)"
    assert listing(data, "share") == [] and manifest(data)["plugin"] is False  # no licence yet
    assert manifest(data)["unused"] == ["old-plugin.deb"]  # the page says why and what to do
    (data / "drivers/files" / prep.LICENCE).touch()
    assert run_prep(data, "x86_64") == "prepared 2.0 (amd64)"
    assert listing(data, "share") == ["fw.bin"] and manifest(data)["plugin"] is True


@needs_dpkg
def test_bundle_wins_over_its_own_inner_debs(data: Path, tmp_path: Path) -> None:
    core = deb(tmp_path, "epsonscan2", {f"{LIB}/libsane-epsonscan2.so": b"so"})
    bundle = tarball(tmp_path, "bundle.tar.gz", {"b/core/epsonscan2.deb": core.read_bytes()})
    install(data, tmp_path, bundle, "bundle", "amd64")
    install(data, tmp_path, core, "core", "amd64")  # the same release uploaded twice
    assert run_prep(data, "x86_64") == "prepared 9.9 (amd64)"
    log = (data / "out/epsonscan2/prepare.log").read_text()
    assert "preparing bundle.tar.gz" in log and "preparing epsonscan2.deb" not in log


@pytest.mark.parametrize("member", ["link-out", "abs-link", "../evil", "/abs"])
def test_tar_members_escaping_or_linking_out_fail(data: Path, tmp_path: Path, member: str) -> None:
    out = tmp_path / "bad.tar.gz"
    with tarfile.open(out, "w:gz") as tar:
        info = tarfile.TarInfo(f"b/{member}" if not member.startswith(("/", "..")) else member)
        if member == "link-out":
            info.type, info.linkname = tarfile.SYMTYPE, "../../../../etc/passwd"
        elif member == "abs-link":
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tar.addfile(info, io.BytesIO(b""))
    install(data, tmp_path, out, "bundle", "amd64")
    assert run_prep(data, "x86_64") == "failed, see prepare.log"
    assert "Error" in (data / "out/epsonscan2/prepare.log").read_text()
    assert listing(data, "lib") == [] and not (data / "evil").exists()


def test_source_is_built_without_the_gui_on_arm64(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tarball(tmp_path, "es2.src.tar.gz", {
        "es2/CMakeLists.txt": b"project(x)\n",
        "es2/src/CMakeLists.txt": b"add_subdirectory(Controller)\nadd_subdirectory(Standalone)\n"
                                  b"add_subdirectory(DetectAlert)\n",
    })  # fmt: skip
    install(data, tmp_path, src, "source", "arm64")
    calls: list[list[str]] = []

    def fake_run(args: list[str | Path], log: Any, **kw: Any) -> None:
        calls.append([str(a) for a in args])
        if args[0] == "cmake":
            lists = Path(args[2]) / "src" / "CMakeLists.txt"
            assert lists.read_text().splitlines() == [
                "add_subdirectory(Controller)",
                "# add_subdirectory(Standalone)",
                "# add_subdirectory(DetectAlert)",
            ]
        else:  # make install into EPSON_INSTALL_ROOT
            (arg,) = [a for a in calls[0] if a.startswith("-DEPSON_INSTALL_ROOT=")]
            root = Path(arg.removeprefix("-DEPSON_INSTALL_ROOT="))
            lib = root / "usr/lib/aarch64-linux-gnu/epsonscan2"
            lib.mkdir(parents=True)
            (lib / "libsane-epsonscan2.so").write_bytes(b"so")

    monkeypatch.setattr(prep, "run", fake_run)
    assert run_prep(data, "aarch64") == "prepared 9.9 (arm64)"
    assert [c[0] for c in calls] == ["cmake", "make"] and calls[1][-1] == "install"
    assert calls[1][3] in ("-j1", "-j2")  # at most two compilers: Pi memory
    assert "-DEPSON_OCR_INSTALL_PATH=/usr/libexec/epsonscan2-ocr/" in calls[0]  # Epson's gap
    assert listing(data, "lib") == ["libsane-epsonscan2.so"]
    # an amd64 file is not used on arm64
    assert manifest(data)["arch"] == "arm64"


class Stop(Exception):
    pass


def test_the_watcher_keeps_going_and_logs_only_changes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    outcomes = iter([OSError("disk full"), "nothing to do", "nothing to do", "prepared 1 (amd64)"])

    def fake(*a: Any, **kw: Any) -> str:
        out = next(outcomes)
        if isinstance(out, Exception):
            raise out
        return out

    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 4:
            raise Stop

    monkeypatch.setattr(prep, "prepare", fake)
    with pytest.raises(Stop):
        prep.main(sleep)
    out = capsys.readouterr()
    assert out.out.splitlines() == ["nothing to do", "prepared 1 (amd64)"]
    assert "disk full" in out.err and waits == [4.0, 2.0, 2.0, 2.0]  # backs off after an error


def test_the_watcher_backs_off_up_to_a_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*a: Any, **kw: Any) -> str:
        raise OSError("disk full")

    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 10:
            raise Stop

    monkeypatch.setattr(prep, "prepare", broken)
    with pytest.raises(Stop):
        prep.main(sleep)
    assert waits[:3] == [4.0, 8.0, 16.0] and waits[-1] == prep.BACKOFF_SECONDS


@needs_dpkg
def test_an_interrupted_run_prepares_again_on_start(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = deb(tmp_path, "epsonscan2", {f"{LIB}/libsane-epsonscan2.so": b"so"})
    install(data, tmp_path, core, "core", "amd64")
    real_run = prep.run

    def stopped(*a: Any, **kw: Any) -> None:
        raise SystemExit(0)  # docker stop (SIGTERM) in the middle of unpacking

    monkeypatch.setattr(prep, "run", stopped)
    with pytest.raises(SystemExit):
        run_prep(data, "x86_64")
    assert not (data / "out/epsonscan2/manifest.json").exists()  # so the next start runs again
    monkeypatch.setattr(prep, "run", real_run)
    assert run_prep(data, "x86_64") == "prepared 9.9 (amd64)"
    (data / "drivers/files" / prep.LICENCE).touch()  # a change, then stopped again
    monkeypatch.setattr(prep, "run", stopped)
    with pytest.raises(SystemExit):
        run_prep(data, "x86_64")
    assert listing(data, "lib") == ["libsane-epsonscan2.so"]  # the old driver still works
    assert manifest(data)["licence"] is False  # the old manifest: its inputs differ, so
    monkeypatch.setattr(prep, "run", real_run)
    assert run_prep(data, "x86_64") == "prepared 9.9 (amd64)"  # the next start runs again


@needs_dpkg
def test_only_the_hashed_copy_is_unpacked(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = deb(tmp_path, "epsonscan2", {f"{LIB}/libsane-epsonscan2.so": b"so"})
    sha = install(data, tmp_path, core, "core", "amd64")
    real_copy = prep.private_copy

    def copy_then_swap(src: Path, dst: Path, size: int) -> None:
        real_copy(src, dst, size)
        src.write_bytes(b"swapped after the copy")  # the app could write the uploads

    monkeypatch.setattr(prep, "private_copy", copy_then_swap)
    assert run_prep(data, "x86_64") == "prepared 9.9 (amd64)"  # from the private, hashed copy
    assert (data / "drivers/files" / sha).read_bytes() == b"swapped after the copy"
    assert listing(data, "lib") == ["libsane-epsonscan2.so"]


@needs_dpkg
def test_a_failed_run_keeps_the_working_driver(data: Path, tmp_path: Path) -> None:
    core = deb(tmp_path, "epsonscan2", {f"{LIB}/libsane-epsonscan2.so": b"so"})
    install(data, tmp_path, core, "core", "amd64", "1.0")
    assert run_prep(data, "x86_64") == "prepared 1.0 (amd64)"
    out = data / "out/epsonscan2"
    working = os.readlink(out / "current")
    broken = deb(tmp_path, "broken", {"usr/share/doc/x": b"no backend"})
    install(data, tmp_path, broken, "core", "amd64", "2.0")  # newer, but no SANE backend
    assert run_prep(data, "x86_64") == "failed, see prepare.log"
    assert os.readlink(out / "current") == working  # never swapped to the half one
    assert listing(data, "lib") == ["libsane-epsonscan2.so"]
    assert manifest(data)["status"] == "failed" and manifest(data)["kept"] == "1.0"
    for name in prep.TREES:  # relative links: the app mounts the volume at another path
        assert os.readlink(out / name) == f"current/{name}"
    assert not working.startswith("/") and (out / working / "lib").is_dir()
    live = working.split("/")[1]
    before = sorted(p.name for p in (out / "gen").iterdir())
    half = before[-1]  # this run's, newer than the one in use
    (data / "drivers/files" / prep.RETRY).write_text("again")
    assert run_prep(data, "x86_64") == "failed, see prepare.log"
    assert manifest(data)["kept"] == "1.0"  # still true after a second failure
    gens = {p.name for p in (out / "gen").iterdir()}
    assert live in gens and half not in gens  # the last run's half one is gone
    for f in (data / "drivers/files").iterdir():
        if f.name not in (prep.RETRY, prep.LICENCE):
            f.unlink()
    assert run_prep(data, "x86_64") == "removed"  # the kept driver goes: said so in the log


@needs_dpkg
def test_the_replaced_generation_stays_for_one_more_run(data: Path, tmp_path: Path) -> None:
    core = deb(tmp_path, "epsonscan2", {f"{LIB}/libsane-epsonscan2.so": b"so"})
    install(data, tmp_path, core, "core", "amd64", "1.0")
    out = data / "out/epsonscan2"
    seen = []
    for token in ("a", "b", "c", "d"):  # quick preparations while a long scan reads `a`
        (data / "drivers/files" / prep.RETRY).write_text(token)
        assert run_prep(data, "x86_64") == "prepared 1.0 (amd64)"
        seen.append(os.readlink(out / "current").split("/")[1])
        if token == "c":  # b replaced a, c started while the scan still read a: a must stay
            assert set(seen) <= {p.name for p in (out / "gen").iterdir()}
    gens = {p.name for p in (out / "gen").iterdir()}
    assert gens == {seen[1], seen[2], seen[3]}  # only the one replaced two runs ago is gone


def test_the_m12_layout_is_converted(data: Path) -> None:
    out = data / "out/epsonscan2"
    for name in prep.TREES:
        (out / name).mkdir(parents=True)
        (out / name / "old").write_text("x")  # real folders, filled in place before m18
    (out / "manifest.json").write_text(json.dumps({"status": "prepared", "inputs": ["x"]}))
    assert run_prep(data, "x86_64") == "removed"  # no files any more
    for name in prep.TREES:
        assert (out / name).is_symlink() and listing(data, name) == []


@needs_dpkg
def test_a_failure_right_after_the_m12_conversion_keeps_nothing(data: Path, tmp_path: Path) -> None:
    out = data / "out/epsonscan2"
    for name in prep.TREES:
        (out / name).mkdir(parents=True)
    (out / "manifest.json").write_text(json.dumps({"status": "prepared", "version": "1.0"}))
    broken = deb(tmp_path, "broken", {"usr/share/doc/x": b"no backend"})
    install(data, tmp_path, broken, "core", "amd64", "2.0")
    assert run_prep(data, "x86_64") == "failed, see prepare.log"
    assert manifest(data)["kept"] is None  # the conversion dropped the old folders


@pytest.mark.parametrize("bad", ["symlink", "oversize", "fifo"])
def test_untrusted_uploads_are_refused_before_copying(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    good = tarball(tmp_path, "b.tar.gz", {"b/core/x.deb": b"x"})
    sha = install(data, tmp_path, good, "bundle", "amd64")
    target = data / "drivers/files" / sha
    target.unlink()
    if bad == "symlink":
        target.symlink_to(good)  # the right bytes, but through a link
    elif bad == "oversize":
        target.write_bytes(good.read_bytes() + bytes(1 << 20))
    else:
        os.mkfifo(target)  # a reader would block forever
    hashed: list[Path] = []
    monkeypatch.setattr(prep, "sha256", lambda p: hashed.append(p) or "")
    assert run_prep(data, "x86_64") == "failed, see prepare.log"
    assert hashed == [] and not (data / "out/epsonscan2/.stage").exists()
    log = (data / "out/epsonscan2/prepare.log").read_text()
    assert ("Too many levels of symbolic links" if bad == "symlink" else "allowlisted size") in log


def test_the_retry_token_is_read_bounded(data: Path) -> None:
    files = data / "drivers/files"
    files.mkdir(parents=True)
    (files / prep.RETRY).write_text("x" * 10_000)
    assert prep.read_token(files / prep.RETRY) == "x" * prep.TOKEN_BYTES
    (files / prep.RETRY).unlink()
    os.mkfifo(files / prep.RETRY)
    assert prep.read_token(files / prep.RETRY) is None  # never blocks
    (files / prep.RETRY).unlink()
    (files / prep.RETRY).mkdir()
    open_fds = len(os.listdir("/proc/self/fd"))
    assert prep.read_token(files / prep.RETRY) is None
    assert len(os.listdir("/proc/self/fd")) == open_fds  # refused without leaking a descriptor
