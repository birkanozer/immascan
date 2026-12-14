"""The allowlist script on synthetic packages, and on the real Epson files when they are on this
machine (they are never in git)."""

import hashlib
import io
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest
from driver_allowlist_add import entries, split_known

ALLOWLIST = Path(__file__).parents[2] / "apps/api/src/immascan_api/drivers_allowlist.json"
PROBE = Path("/data/immascan-probe/epsonscan2")
MODELS = "Resources/Models"
needs_dpkg = pytest.mark.skipif(not shutil.which("dpkg-deb"), reason="needs dpkg-deb")


def model(pid: str) -> bytes:
    return json.dumps({"HardwareInfo": {"ESModelID": {"string": "0001"},
                                        "ESProductID": {"string": pid}}}).encode()  # fmt: skip


def tarball(path: Path, members: dict[str, bytes]) -> Path:
    with tarfile.open(path, "w:gz") as tar:
        for rel, data in members.items():
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def deb(tmp: Path, name: str, version: str, files: dict[str, bytes]) -> bytes:
    root = tmp / name
    (root / "DEBIAN").mkdir(parents=True)
    (root / "DEBIAN" / "control").write_text(
        f"Package: {name}\nVersion: {version}\nArchitecture: amd64\nMaintainer: x\nDescription: x\n"
    )
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    subprocess.run(["dpkg-deb", "--build", "--root-owner-group", root, tmp / f"{name}.deb"],
                   check=True, capture_output=True)  # fmt: skip
    return (tmp / f"{name}.deb").read_bytes()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@needs_dpkg
def test_bundle_gives_itself_and_its_inner_debs(tmp_path: Path) -> None:
    lib = f"usr/lib/x86_64-linux-gnu/epsonscan2/{MODELS}"
    core = deb(tmp_path, "epsonscan2", "1.2.10.0-1", {
        f"{lib}/ES0001/WW/ES0001.json": model("1407"),
        f"{lib}/ES0002/JP/ES0002.json": model("115D"),
        f"{lib}/ES0002/US/ES0002.json": model("115D"),
        f"{lib}/epsonscan2.rules": b'ATTRS{idProduct}=="019f"',  # not what Epson's finder reads
    })  # fmt: skip
    plugin = deb(tmp_path, "epsonscan2-non-free-plugin", "1.0.0.7-1", {"usr/share/x": b"x"})
    top = "epsonscan2-bundle-1.2.10.0.x86_64.deb"
    bundle = tarball(tmp_path / f"{top}.tar.gz", {
        f"{top}/install.sh": b"#!/bin/sh\n", f"{top}/core/epsonscan2_1.2.10.0-1_amd64.deb": core,
        f"{top}/plugins/plugin_1.0.0.7-1_amd64.deb": plugin,
    })  # fmt: skip
    got = entries(bundle)
    usb = ["04b8:115d", "04b8:1407"]
    common = {"brand": "epson", "product": "Epson Scan 2", "version": "1.2.10.0", "arch": "amd64"}
    assert got == [
        common | {"name": bundle.name, "kind": "bundle", "sha256": sha(bundle.read_bytes()),
                  "size": bundle.stat().st_size, "usb": usb},
        common | {"name": "epsonscan2_1.2.10.0-1_amd64.deb", "kind": "core", "sha256": sha(core),
                  "size": len(core), "usb": usb},
        common | {"name": "plugin_1.0.0.7-1_amd64.deb", "kind": "plugin", "sha256": sha(plugin),
                  "size": len(plugin), "usb": []},  # the plugin's own version is not the release
    ]  # fmt: skip
    assert list(got[0])[-1] == "usb"  # last, so an allowlist line starts with what a reviewer reads


def test_source_tarball(tmp_path: Path) -> None:
    top = "epsonscan2-1.2.10.0-1"
    src = tarball(tmp_path / f"{top}.src.tar.gz", {
        f"{top}/CMakeLists.txt": b"", f"{top}/{MODELS}/ES0001/WW/ES0001.json": model("0129"),
    })  # fmt: skip
    (got,) = entries(src)
    assert (got["kind"], got["arch"], got["version"], got["usb"]) == (
        "source", "arm64", "1.2.10.0", ["04b8:0129"]
    )  # fmt: skip


def test_other_files_are_refused(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        entries(tarball(tmp_path / "something.tar.gz", {"a": b""}))


def test_no_supported_ids_is_refused(tmp_path: Path) -> None:
    top = "epsonscan2-1.2.10.0-1"
    src = tarball(tmp_path / f"{top}.src.tar.gz", {f"{top}/CMakeLists.txt": b""})
    with pytest.raises(SystemExit, match="no supported USB ids"):
        entries(src)  # Epson moved its model files: never print "usb": []


def test_unexpected_bundle_layout_is_refused(tmp_path: Path) -> None:
    top = "epsonscan2-bundle-1.0.x86_64.deb"
    bundle = tarball(tmp_path / f"{top}.tar.gz", {f"{top}/install.sh": b""})
    with pytest.raises(SystemExit, match="one core"):
        entries(bundle)


def test_a_file_already_on_the_allowlist_is_refused() -> None:
    allowlist = {"releases": {"1.0": ["04b8:0001"]},
                 "files": [{"name": "p.deb", "version": "1.0", "sha256": "a" * 64}]}  # fmt: skip
    bundle = {"name": "b.tar.gz", "version": "2.0", "kind": "bundle", "sha256": "b" * 64}
    plugin = {"name": "p.deb", "version": "2.0", "kind": "plugin", "sha256": "a" * 64}
    new = [bundle | {"usb": ["04b8:0002"]}, plugin | {"usb": []}]
    releases, files, refused = split_known(new, allowlist)
    assert releases == ['"2.0": ["04b8:0002"]']  # the ids once per release
    assert [json.loads(f) for f in files] == [bundle]  # a reused plugin: one hash, one entry
    assert len(refused) == 1 and "p.deb" in refused[0] and "1.0" in refused[0]
    new[0] |= {"version": "1.0", "usb": ["04b8:0003"]}  # a known release, other ids
    assert "differ" in split_known(new[:1], allowlist)[2][0]


@pytest.mark.parametrize(
    ("rel", "sha256", "l3350"),
    [
        ("epsonscan2-bundle-6.7.80.0.x86_64.deb.tar.gz",
         "e403d8338f4705b28244b8eef6833ae8a29a932f234b15b429798c78b5d70f01", False),
        ("v94/epsonscan2-bundle-6.7.94.0.x86_64.deb.tar.gz",
         "c576ddf6f2478f3598791cdb52f9ae6e37476e653bb7ec6c7b568bcc090d9311", True),
        ("v94/epsonscan2-6.7.94.0-1.src.tar.gz",
         "4fbf42d00b6d2078719a655158c677c9cccce6b53e56bc1ca89c97bab26f0350", True),
    ],
)  # fmt: skip
def test_real_epson_files_match_the_allowlist(rel: str, sha256: str, l3350: bool) -> None:
    path = PROBE / rel
    if not path.is_file() or not shutil.which("dpkg-deb"):
        pytest.skip("needs the real Epson files (never in git) and dpkg-deb")
    got = entries(path)
    assert got[0]["sha256"] == sha256 and ("04b8:1407" in got[0]["usb"]) is l3350
    allowlist = json.loads(ALLOWLIST.read_text())  # what the script reads is what was committed
    assert all({k: v for k, v in e.items() if k != "usb"} in allowlist["files"] for e in got)
    assert allowlist["releases"][got[0]["version"]] == got[0]["usb"]
