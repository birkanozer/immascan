"""One-shot driver preparation: the `immascan-drivers` container runs this once the app is up,
with no network and not as root. Standard library only, so the image needs just this file and
the allowlist next to it.

It reads the uploads folder (/in, the app's /data/drivers/files, mounted read-only): the
allowlisted files, named by sha256 and hashed again here because the app can write that folder,
plus the licence flag and the retry request. It fills /drivers/epsonscan2/{lib,share,libexec} in
the `drivers` volume, which the app mounts read-only and its image links from the paths Epson's
driver expects, so the running app sees a new driver without a restart. amd64 unpacks the
bundle's debs (`dpkg-deb -x`, never package scripts; the non-free plugin only after the user
accepted Epson's licence); arm64 builds the SANE backend from the source tarball.

Unchanged inputs, licence choice, image version and retry request mean no work, also after a
failure (a source build takes long): the user retries from the app. It always exits 0; a failure
is written to manifest.json and prepare.log for the app to show."""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ALLOWLIST = Path(__file__).with_name("drivers_allowlist.json")
LICENCE = "plugin-licence-accepted"  # these two names are shared with drivers.py
RETRY = "retry-preparation"
ARCH = {"x86_64": ("amd64", "x86_64-linux-gnu"), "aarch64": ("arm64", "aarch64-linux-gnu")}
# the source build needs no Qt: the GUI and the tray helper are left out
NO_GUI = ("add_subdirectory(Standalone)", "add_subdirectory(DetectAlert)")


OCR = "usr/libexec/epsonscan2-ocr"
GCC14 = " ".join(
    f"-Wno-error={w}"
    for w in ("implicit-function-declaration", "incompatible-pointer-types", "int-conversion")
)


def trees(multiarch: str) -> dict[str, str]:
    """Output folder -> where the driver's files sit in its install root."""
    return {
        "lib": f"usr/lib/{multiarch}/epsonscan2",
        "share": "usr/share/epsonscan2",  # firmware (plugin)
        "libexec": OCR,  # network scanning fails without it (plugin)
    }


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def empty(folder: Path) -> None:
    for p in folder.iterdir():
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink()


def run(args: list[str | Path], log: Any, **kw: Any) -> None:
    log.write(f"$ {' '.join(map(str, args))}\n")
    log.flush()
    subprocess.run(args, stdout=log, stderr=subprocess.STDOUT, check=True, **kw)


def extract(tarball: Path, dest: Path) -> Path:
    """Unpack with the `data` filter (no absolute paths, links out, devices or setuid) and return
    the single top folder."""
    with tarfile.open(tarball) as tar:
        tar.extractall(dest, filter="data")
    (top,) = [p for p in dest.iterdir() if p.is_dir()]
    return top


def unpack_bundle(bundle: Path, stage: Path, root: Path, plugin: bool, log: Any) -> bool:
    """The core deb, and the plugin deb when allowed, unpacked into `root`. True if the plugin
    was installed."""
    top = extract(bundle, stage / "bundle")
    debs = sorted((top / "core").glob("*.deb"))
    plugins = sorted((top / "plugins").glob("*.deb")) if plugin else []
    if not debs:
        raise RuntimeError("no core package in the bundle")
    for deb in debs + plugins:
        run(["dpkg-deb", "-x", deb, root], log)
    return bool(plugins)


def build_source(tarball: Path, stage: Path, root: Path, log: Any) -> None:
    """Build the driver libraries and the SANE backend (no GUI) and install them into `root`."""
    top = extract(tarball, stage / "src")
    lists = top / "src" / "CMakeLists.txt"
    text = lists.read_text()
    for line in NO_GUI:
        text = text.replace(line, f"# {line}")
    lists.write_text(text)
    build = stage / "build"
    # Epson's CMake files never set EPSON_OCR_INSTALL_PATH, which the code needs to compile (it is
    # the plugin's OCR path, and arm64 has no plugin); its bundled zlib predates GCC 14's errors
    run(["cmake", "-S", top, "-B", build, "-DCMAKE_BUILD_TYPE=Release",
         f"-DEPSON_INSTALL_ROOT={root}", f"-DEPSON_OCR_INSTALL_PATH=/{OCR}/",
         f"-DCMAKE_C_FLAGS={GCC14}"], log)  # fmt: skip
    jobs = min(2, os.cpu_count() or 1)  # a Pi with 4 GB runs out of memory with more
    run(["make", "-C", build, f"-j{jobs}", "install"], log)


def prepare(folder: Path, drivers: Path, machine: str | None = None, image: str = "dev") -> str:
    """Prepare from the uploads in `folder` into `drivers`; returns the outcome for the log.
    Raises only on unexpected I/O errors."""
    arch, multiarch = ARCH.get(machine or platform.machine(), ("unsupported", ""))
    out = drivers / "epsonscan2"
    layout = trees(multiarch)
    for name in layout:
        (out / name).mkdir(parents=True, exist_ok=True)
    allow = {e["sha256"]: e for e in json.loads(ALLOWLIST.read_text())}
    inputs = sorted(p.name for p in folder.iterdir() if p.name in allow) if folder.is_dir() else []
    try:
        retry: str | None = (folder / RETRY).read_text()
    except OSError:
        retry = None
    manifest: dict[str, Any] = {
        "inputs": inputs, "licence": (folder / LICENCE).is_file(), "image": image, "retry": retry,
    }  # fmt: skip
    manifest_path = out / "manifest.json"
    try:
        old = json.loads(manifest_path.read_text())
    except OSError, ValueError:
        old = {}
    if old and all(old.get(k) == v for k, v in manifest.items()):
        return "nothing to do"
    licence = manifest["licence"]
    manifest["arch"] = arch
    manifest_path.unlink(missing_ok=True)  # written last: no manifest means "in progress"
    for name in layout:
        empty(out / name)
    stage = out / ".stage"  # same file system as the trees, so moving them in is a rename
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir()
    log_path = out / "prepare.log"
    try:
        with log_path.open("w") as log:
            ours = [allow[s] for s in inputs if allow[s]["arch"] == arch]
            if not ours:
                manifest["status"] = "absent"
                return "nothing to do" if not inputs else f"no driver file for {arch}"
            for e in ours:
                if sha256(folder / e["sha256"]) != e["sha256"]:
                    raise RuntimeError(f"checksum mismatch: {e['name']}")
            root = stage / "root"
            root.mkdir()
            plugin = False
            for e in ours:
                log.write(f"preparing {e['name']}\n")
                path = folder / e["sha256"]
                if e["kind"] == "bundle":
                    plugin = unpack_bundle(path, stage, root, licence, log) or plugin
                elif e["kind"] == "plugin" and licence:
                    run(["dpkg-deb", "-x", path, root], log)
                    plugin = True
                elif e["kind"] == "source":
                    build_source(path, stage, root, log)
            if not (root / layout["lib"] / "libsane-epsonscan2.so").is_file():
                raise RuntimeError("the SANE backend is missing after preparation")
            for name, rel in layout.items():
                if (src := root / rel).is_dir():
                    for p in src.iterdir():
                        p.rename(out / name / p.name)
            manifest |= {"status": "prepared", "plugin": plugin, "version": ours[0]["version"]}
            log.write("prepared\n")
            return f"prepared {ours[0]['version']} ({arch})"
    except Exception as e:
        with log_path.open("a") as log:
            log.write("".join(traceback.format_exception_only(e)))
        for name in layout:  # never leave half a driver behind
            empty(out / name)
        manifest["status"] = "failed"
        return "failed, see prepare.log"
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        manifest["prepared_at"] = datetime.now(UTC).isoformat()
        manifest_path.write_text(json.dumps(manifest))


def main() -> int:
    try:
        env = os.environ.get
        done = prepare(
            Path(env("IMMASCAN_DRIVER_FILES", "/in")),
            Path(env("IMMASCAN_DRIVERS", "/drivers")),
            image=env("IMMASCAN_VERSION", "dev"),
        )
        print(done, flush=True)
    except Exception:
        traceback.print_exc()  # the app shows "absent"
    return 0


if __name__ == "__main__":
    sys.exit(main())
