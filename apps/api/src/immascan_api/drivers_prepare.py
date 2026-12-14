"""Driver preparation, a watcher: the `immascan-drivers` container runs this for as long as the
app runs, with no network and not as root. Standard library only, so the image needs just this
file and the allowlist next to it.

It reads the uploads folder (/in, the app's /data/drivers/files, mounted read-only): the
allowlisted files, named by sha256, plus the licence flag and the retry request. A file is
opened without following links, must be a regular file of its allowlisted size, and is copied
into the volume's private stage and hashed there before anything unpacks it, because the app can
write the uploads folder. It fills a new generation in the `drivers` volume and swaps it in as
/drivers/epsonscan2/current, which lib/share/libexec point through (relative links); the app
mounts the volume read-only and its image links those from the paths Epson's driver expects, so
the running app sees a new driver at its next scan (scanimage loads the backend per run): no
restart, no compose command. amd64 unpacks the bundle's debs, or the core and plugin debs
uploaded on their own (`dpkg-deb -x`, never package scripts; the non-free plugin only after the
user accepted Epson's licence); arm64 builds the SANE backend from the source tarball. With
files of several releases, only the newest is used.

Unchanged inputs (sha256 names), licence choice, image version and retry request mean no work,
also after a failure (a source build takes long): the user retries from the app (which also
asks again whenever it accepts a file). So a recreated container keeps the prepared driver in
the volume. A failure is written to manifest.json and prepare.log for the app to show and keeps
the driver in use; a run cut off midway keeps the old manifest, whose inputs differ, so it runs
again."""

import hashlib
import json
import os
import platform
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

ALLOWLIST = Path(__file__).with_name("drivers_allowlist.json")
LICENCE = "plugin-licence-accepted"  # these two names are shared with drivers.py
RETRY = "retry-preparation"
POLL_SECONDS = 2.0
BACKOFF_SECONDS = 300.0  # the longest wait after errors in a row
TOKEN_BYTES = 64  # the app's retry token is an ISO timestamp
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


TREES = tuple(trees(""))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def machine_arch(machine: str | None = None) -> tuple[str, str]:
    """(Debian arch, multiarch triplet) of this machine; "unsupported" elsewhere."""
    return ARCH.get(machine or platform.machine(), ("unsupported", ""))


def release(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in version.split("."))


def safe_open(path: Path, size: int | None = None) -> BinaryIO:
    """Open a file from the uploads folder, which the app can write: never through a symlink,
    never a FIFO or device (O_NONBLOCK: the watcher must not hang), and when `size` is given,
    only a regular file of exactly that size."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or (size is not None and st.st_size != size):
        os.close(fd)
        raise RuntimeError(f"not a regular file of the allowlisted size: {path.name}")
    return os.fdopen(fd, "rb")


def private_copy(src: Path, dst: Path, size: int) -> None:
    """Copy at most size + 1 bytes of an upload into the private stage."""
    with safe_open(src, size) as f, dst.open("wb") as out:
        left = size + 1
        while left and (block := f.read(min(1 << 20, left))):
            out.write(block)
            left -= len(block)
    if dst.stat().st_size != size:
        raise RuntimeError(f"size changed while copying: {src.name}")


def read_token(path: Path) -> str | None:
    """The retry request: a short token (the app writes a timestamp), read bounded."""
    try:
        with safe_open(path) as f:
            return f.read(TOKEN_BYTES).decode(errors="replace")
    except OSError, RuntimeError:
        return None


def write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def link(path: Path, target: str) -> None:
    """Point `path` at `target` (relative: the app mounts the volume at another path) in one
    rename, so a reader sees the old or the new target, never none."""
    tmp = path.with_name(f".{path.name}.new")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    os.replace(tmp, path)


def generations(out: Path) -> None:
    """The fixed links lib/share/libexec -> current/<name>, and gen/ for the trees. Before m18
    the three were real folders: moved out of the way once.
    shortcut: the m12 layout loses its driver for the one preparation that converts it, fine
    since a new image prepares again anyway; drop this once no m12 volume is left."""
    (out / "gen").mkdir(parents=True, exist_ok=True)
    for name in TREES:
        p = out / name
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        if not p.is_symlink():
            link(p, f"current/{name}")
    if current(out) is None:  # an empty generation: the links never dangle
        first = out / "gen" / str(time.time_ns())
        for name in TREES:
            (first / name).mkdir(parents=True)
        link(out / "current", f"gen/{first.name}")


def current(out: Path) -> str | None:
    try:
        return os.readlink(out / "current").split("/")[-1]
    except OSError:
        return None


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
    Raises only on unexpected I/O errors.

    Each preparation fills a new generation gen/<id>/{lib,share,libexec}; only a complete one
    becomes `current` (one link swap), so a failed or interrupted run leaves the driver that
    works in place, and a scan running meanwhile keeps its files. Older generations are removed
    at the start of the next preparation. The manifest is replaced last."""
    arch, multiarch = machine_arch(machine)
    out = drivers / "epsonscan2"
    layout = trees(multiarch)
    allow = {e["sha256"]: e for e in json.loads(ALLOWLIST.read_text())["files"]}
    inputs = sorted(p.name for p in folder.iterdir() if p.name in allow) if folder.is_dir() else []
    manifest: dict[str, Any] = {
        "inputs": inputs, "licence": (folder / LICENCE).is_file(), "image": image,
        "retry": read_token(folder / RETRY),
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
    generations(out)
    live = current(out)
    # keep the one in use and the one it replaced (a long scan may still read it); half-done
    # generations of failed or cut-off runs are newer than the one in use and go too
    older = sorted((g for g in (out / "gen").iterdir() if live and int(g.name) < int(live)),
                   key=lambda g: int(g.name))  # fmt: skip
    keep = {live, *(g.name for g in older[-1:])}
    for g in (out / "gen").iterdir():
        if g.name not in keep:
            shutil.rmtree(g)
    gen = out / "gen" / str(time.time_ns())
    for name in TREES:
        (gen / name).mkdir(parents=True)
    stage = out / ".stage"  # same file system as the generation, so moving files in is a rename
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir()
    log_path = out / "prepare.log"
    try:
        with log_path.open("w") as log:
            ours = [allow[s] for s in inputs if allow[s]["arch"] == arch]
            if not (cores := [e for e in ours if e["kind"] != "plugin"]):
                link(out / "current", f"gen/{gen.name}")  # an empty one: no driver
                manifest["status"] = "absent"
                if old.get("status") == "prepared" or old.get("kept"):
                    return "removed"
                return "nothing to do" if not inputs else f"no driver file for {arch}"
            # the newest release uploaded; a plugin deb pairs with the core of its own release
            version = max((e["version"] for e in cores), key=release)
            manifest["unused"] = sorted(e["name"] for e in ours if e["version"] != version)
            ours = [e for e in ours if e["version"] == version]
            if any(e["kind"] == "bundle" for e in ours):  # it holds the debs: never unpack twice
                ours = [e for e in ours if e["kind"] not in ("core", "plugin")]
            for e in ours:  # the app can write the uploads: unpack only the bytes hashed here
                private_copy(folder / e["sha256"], stage / e["sha256"], e["size"])
                if sha256(stage / e["sha256"]) != e["sha256"]:
                    raise RuntimeError(f"checksum mismatch: {e['name']}")
            root = stage / "root"
            root.mkdir()
            plugin = False
            for e in ours:
                log.write(f"preparing {e['name']}\n")
                path = stage / e["sha256"]
                if e["kind"] == "bundle":
                    plugin = unpack_bundle(path, stage, root, licence, log) or plugin
                elif e["kind"] == "core" or (e["kind"] == "plugin" and licence):
                    run(["dpkg-deb", "-x", path, root], log)
                    plugin = plugin or e["kind"] == "plugin"
                elif e["kind"] == "source":
                    build_source(path, stage, root, log)
            if not (root / layout["lib"] / "libsane-epsonscan2.so").is_file():
                raise RuntimeError("the SANE backend is missing after preparation")
            for name, rel in layout.items():
                if (src := root / rel).is_dir():
                    for p in src.iterdir():
                        p.rename(gen / name / p.name)
            link(out / "current", f"gen/{gen.name}")
            manifest |= {"status": "prepared", "plugin": plugin, "version": version}
            log.write("prepared\n")
            return f"prepared {version} ({arch})"
    except Exception as e:
        with log_path.open("a") as log:
            log.write("".join(traceback.format_exception_only(e)))
        # the generation in use stays; say which version it holds, so the page stays true
        kept = old.get("version") if old.get("status") == "prepared" else old.get("kept")
        working = (out / "lib" / "libsane-epsonscan2.so").is_file()
        manifest |= {"status": "failed", "kept": kept if working else None}
        return "failed, see prepare.log"
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        # stopped midway (docker stop): no status yet, so the old manifest stays; its inputs
        # differ from the current ones, so the next start runs again
        if "status" in manifest:
            manifest["prepared_at"] = datetime.now(UTC).isoformat()
            write_json(manifest_path, manifest)


def main(sleep: Callable[[float], None] = time.sleep) -> None:
    """Watch the uploads: prepare whenever the files, the licence choice or a retry request
    change (the check costs a folder listing and two small reads), forever. Prints an outcome
    only when it changes."""
    env = os.environ.get
    last = None
    wait = POLL_SECONDS
    while True:
        try:
            done = prepare(
                Path(env("IMMASCAN_DRIVER_FILES", "/in")),
                Path(env("IMMASCAN_DRIVERS", "/drivers")),
                image=env("IMMASCAN_VERSION", "dev"),
            )
        except Exception as e:  # the app shows the last state; back off, then try again
            done = repr(e)
            if done != last:
                traceback.print_exc()
            wait = min(wait * 2, BACKOFF_SECONDS)
        else:
            if done != last:
                print(done, flush=True)
            wait = POLL_SECONDS
        last = done
        sleep(wait)


if __name__ == "__main__":
    # docker stop: exit at once; an interrupted run keeps the last manifest, reruns on start
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    main()
