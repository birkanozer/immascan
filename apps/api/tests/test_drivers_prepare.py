"""The driver preparation script with synthetic debs and tarballs (never real Epson files)."""

import hashlib
import io
import json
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


def install(data: Path, tmp: Path, path: Path, kind: str, arch: str) -> str:
    """Put `path` into drivers/files/ under its sha256 and on the allowlist."""
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    files = data / "drivers" / "files"
    files.mkdir(parents=True, exist_ok=True)
    shutil.copy(path, files / sha)
    allow = tmp / "allow.json"
    entries = json.loads(allow.read_text()) if allow.exists() else []
    entries.append({"name": path.name, "version": "9.9", "arch": arch, "kind": kind,
                    "sha256": sha, "size": path.stat().st_size, "page": "x"})  # fmt: skip
    allow.write_text(json.dumps(entries))
    return sha


@pytest.fixture
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(prep, "ALLOWLIST", tmp_path / "allow.json")
    (tmp_path / "allow.json").write_text("[]")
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
    lib_dir = data / "out/epsonscan2/lib"
    run_prep(data, "x86_64")  # first start, no files yet: creates the folders
    inode = lib_dir.stat().st_ino
    sha = install(data, tmp_path, bundle, "bundle", "amd64")

    assert run_prep(data, "x86_64") == "prepared 9.9 (amd64)"  # licence missing: core only
    assert listing(data, "lib") == ["libsane-epsonscan2.so"] and listing(data, "share") == []
    assert manifest(data) | {"prepared_at": None} == {
        "inputs": [sha], "licence": False, "arch": "amd64", "status": "prepared",
        "plugin": False, "version": "9.9", "prepared_at": None, "image": "dev", "retry": None,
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
    assert lib_dir.stat().st_ino == inode  # filled in place
    assert not (data / "out/epsonscan2/.stage").exists()

    (data / "drivers/files" / sha).unlink()
    assert run_prep(data, "x86_64") == "nothing to do"
    assert listing(data, "lib") == listing(data, "share") == []
    assert manifest(data)["status"] == "absent"


@needs_dpkg
def test_tampered_file_fails_cleanly_and_is_retried(data: Path, tmp_path: Path) -> None:
    core = deb(tmp_path, "epsonscan2", {f"{LIB}/libsane-epsonscan2.so": b"so"})
    bundle = tarball(tmp_path, "bundle.tar.gz", {"b/core/epsonscan2.deb": core.read_bytes()})
    sha = install(data, tmp_path, bundle, "bundle", "amd64")
    good = (data / "drivers/files" / sha).read_bytes()
    (data / "drivers/files" / sha).write_bytes(b"tampered")
    assert run_prep(data, "x86_64") == "failed, see prepare.log"
    assert manifest(data)["status"] == "failed" and listing(data, "lib") == []
    assert "checksum mismatch" in (data / "out/epsonscan2/prepare.log").read_text()
    (data / "drivers/files" / sha).write_bytes(good)
    assert run_prep(data, "x86_64") == "nothing to do"  # no automatic retry of the same inputs
    assert manifest(data)["status"] == "failed"
    (data / "drivers/files" / prep.RETRY).write_text("2026-12-10T20:00:00+00:00")  # the button
    assert run_prep(data, "x86_64") == "prepared 9.9 (amd64)"
    assert run_prep(data, "x86_64") == "nothing to do"
    assert run_prep(data, "x86_64", image="1.2.0") == "prepared 9.9 (amd64)"  # a new image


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


def test_main_never_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any) -> str:
        raise OSError("disk full")

    monkeypatch.setattr(prep, "prepare", boom)
    assert prep.main() == 0
