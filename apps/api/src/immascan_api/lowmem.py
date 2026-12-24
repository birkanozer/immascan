"""Low-memory mode (m34): a Pi Zero 2 W gives the container about 320 MB with swap off. On by
itself when the memory this process may use (the cgroup's limit, else the host's MemTotal) is
at most 1024 MiB, or forced with IMMASCAN_LOW_MEMORY=1/0. It changes defaults only (an explicit
setting or variable still wins): orientation v1 without the first-start benchmark, printed-date
reading off, lean ONNX sessions released after each job, and jobs forked one by one from a zygote
(`zygote.py`) instead of a pool worker that imports the app a second time, a login that waits for
a heavy job (`turn`), faces searched on a smaller copy, and temporary files on the data volume
(/tmp is RAM in the compose file).

`python -m immascan_api.lowmem` prints the allocator, libvips and temp folder variables as shell
exports when the mode is on (the image's entrypoint evals them: they must be set before the
interpreter starts); a variable already set is left alone."""

import contextlib
import ctypes
import fcntl
import gc
import math
import shlex
import shutil
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import IO, Any, Literal

from immascan_api.config import Settings

LIMIT = 1024 << 20  # without the mode the container takes 750 MB, 1010 with MI-GAN (m34 report)
CGROUPS = (  # v2, then v1 (its "no limit" is a huge number)
    Path("/sys/fs/cgroup/memory.max"),
    Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
)
MEMINFO = Path("/proc/meminfo")
ENV = {
    "MALLOC_ARENA_MAX": "2",
    "MALLOC_MMAP_THRESHOLD_": "131072",
    "MALLOC_TRIM_THRESHOLD_": "131072",
    "VIPS_CONCURRENCY": "1",
    # a decoded page (A4 at 300 dpi: 26 MB, at 600: 104) lies in an unlinked file in TMPDIR, whose
    # pages the kernel can drop, not on the heap; smaller pictures spare the SD card
    "VIPS_DISC_THRESHOLD": "8m",
    # numpy's and OpenCV's OpenBLAS start their thread pools at import: one thread each means no
    # thread at all, so the zygote forks from a single-threaded process
    "OPENBLAS_NUM_THREADS": "1",
}

# job kinds whose peak leaves no room for a login's 64 MB (reports/*_m34-zero2w-sim). `disc_import`
# takes its turns itself: not while it copies a video, which takes minutes and no memory
HEAVY = frozenset(
    [
        "scan_split",
        "scan_crop",
        "photo_render",
        "photo_faces",
        "photo_dust",
        "photo_ocr",
        "re_embed",
        "orientation_benchmark",
        "photo_analyse",
        "video_scan",
    ]
)
LOGIN_WAIT = 50.0  # seconds a login waits for such a job; proxies often give up at 60


def read_memory(cgroups: Iterable[Path], meminfo: Path) -> int | None:
    """Bytes this process may use: the smaller of the cgroup limit ("max": none) and MemTotal;
    None when neither can be read."""
    sizes = []
    for cgroup in cgroups:
        with contextlib.suppress(OSError):
            if (raw := cgroup.read_text().strip()).isdigit():
                sizes.append(int(raw))
    with contextlib.suppress(OSError, ValueError, IndexError):
        for line in meminfo.read_text().splitlines():
            if line.startswith("MemTotal:"):
                sizes.append(int(line.split()[1]) * 1024)
    return min(sizes, default=None)


@cache
def memory() -> int | None:
    return read_memory(CGROUPS, MEMINFO)


@dataclass(frozen=True)
class State:
    on: bool
    by: Literal["env", "memory"]  # IMMASCAN_LOW_MEMORY, or the memory found
    memory_mb: int | None


def state() -> State:
    found = memory()
    mb = None if found is None else found >> 20
    if (forced := Settings.from_env().low_memory) is not None:
        return State(forced, "env", mb)
    return State(found is not None and found <= LIMIT, "memory", mb)


def active() -> bool:
    return state().on


def ort_options(threads: int) -> Any:
    """ONNX Runtime session options: `threads` intra-op threads, or in low-memory mode one thread
    with the arena and memory pattern off (t01: -85 MB on a worker; slower, not wrong)."""
    import onnxruntime as ort  # only where a model runs

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    if active():
        opts.intra_op_num_threads = 1
        opts.enable_cpu_mem_arena = opts.enable_mem_pattern = False
    return opts


def release() -> None:
    """After a job or a `room` in low-memory mode: drop every cached model session and photo copy,
    collect, and give freed heap back to the system. A zygote's child exits anyway; this is for
    the pool fallback and the API process, which lives on."""
    from immascan_api import embeddings, exiftool, faces, imaging, ocr, restore

    for cached in (
        embeddings._session,
        ocr._sessions,
        imaging._orient_session,
        imaging._orient_head,
        imaging._yunet,
        faces._load_sface,
        restore._migan,
        restore._stats_copy,
        restore._preview_master,
    ):
        cached.cache_clear()
    exiftool.rest()  # 40 MB
    gc.collect()
    with contextlib.suppress(OSError, AttributeError):  # not glibc: nothing to trim
        ctypes.CDLL("libc.so.6").malloc_trim(0)


def sweep(data: Path) -> None:
    """Drop from the temp folder what a killed job left there a day ago or earlier: an export's
    folder of full-size copies, libvips' files (named ones where the volume has no O_TMPFILE).
    Not all of it: a worker container uses the folder too. At start and in the daily clean-up."""
    with contextlib.suppress(OSError):  # no folder: the mode was never on
        for old in (data / "tmp").iterdir():
            with contextlib.suppress(OSError):  # gone meanwhile
                if old.lstat().st_mtime < time.time() - 86400:
                    if old.is_dir() and not old.is_symlink():
                        shutil.rmtree(old, ignore_errors=True)
                    else:
                        old.unlink()


def temp_folder(data: Path) -> dict[str, str]:
    """TMPDIR on the data volume; nothing if it cannot be made."""
    folder = data / "tmp"
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return {}
    sweep(data)
    return {"TMPDIR": str(folder)}


class Busy(Exception):
    """`turn(or_busy=True)`: the wait is over and somebody else still has the turn."""


def _lock(f: IO[bytes], end: float) -> bool:
    """False: somebody else still holds it at `end`."""
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= end:
                return False
            time.sleep(0.05)
        except OSError:  # a volume without locks (some network shares): go on without a turn
            return True


@contextlib.contextmanager
def turn(wait: float = math.inf, or_busy: bool = False) -> Iterator[None]:
    """Low-memory mode: one at a time, across processes, for what does not fit next to each other:
    a job of a HEAVY kind, a password hash (argon2 takes 64 MB), a request that decodes a photo.
    In the order they came: who waits holds the door, so jobs in a row cannot keep a login out.
    After `wait` seconds it goes ahead anyway, or raises Busy."""
    if not active():
        yield
        return
    data, end = Settings.from_env().data, time.monotonic() + wait
    with contextlib.ExitStack() as files:  # closing a file unlocks it
        with contextlib.suppress(OSError):  # a data folder that takes no new file: no turn
            f = files.enter_context((data / "memory.lock").open("ab"))
            door = files.enter_context((data / "memory.door").open("ab"))
            _lock(door, end)
            mine = _lock(f, end)
            door.close()
            if or_busy and not mine:
                raise Busy
        yield


@contextlib.contextmanager
def room(wait: float = math.inf, or_busy: bool = False) -> Iterator[None]:
    """A `turn` that gives back what was loaded in it."""
    with turn(wait, or_busy):
        try:
            yield
        finally:
            if active():
                release()


def exports(environ: dict[str, str]) -> str:
    """Shell lines for the entrypoint: the variables not set already, when the mode is on."""
    if not active():
        return ""
    found = ENV | temp_folder(Settings.from_env().data)
    return "".join(f"export {k}={shlex.quote(v)}\n" for k, v in found.items() if k not in environ)


if __name__ == "__main__":
    import os

    print(exports(dict(os.environ)), end="")
