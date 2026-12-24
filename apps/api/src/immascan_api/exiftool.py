"""Runs exiftool (GPL: as a subprocess only), bounded in time, memory and output: a file from a disc
decides how large its tags are and how long they take."""

import contextlib
import itertools
import re
import resource
import selectors
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any

SECONDS, OUTPUT = 120, 8 << 20
MEMORY = 128 << 20  # measured: 82 for a 420 MB TIFF in strips, more only for very many tiles
WORN = 64 << 20  # a kept one that takes this much is replaced: the next file has all the room again
# what an argument file does not hand on as it is
NOT_A_LINE = re.compile(r"^$|^[\s#]|[\r\n]|\s=|= ")

_own = threading.local()  # keeping: inside `keep`; kept: its process
_numbers = itertools.count(1)


class ExiftoolError(Exception):
    """It could not run, or was stopped at a limit."""


@contextlib.contextmanager
def keep() -> Iterator[None]:
    """Inside, the calls of this thread share one exiftool: to start it takes 0.3 s on a PC and
    longer on a Pi, to read or write a photo's tags 10 ms. Each call keeps its own limits."""
    _own.keeping = True
    try:
        yield
    finally:
        _own.keeping = False
        rest()


def rest() -> None:
    """End the kept process, which holds 40 MB. The next call starts another."""
    if proc := getattr(_own, "kept", None):
        _own.kept = None
        proc.kill()
        proc.communicate()


def _start() -> subprocess.Popen[bytes]:
    pipe = subprocess.PIPE
    # exiftool does not end when this process is killed: it goes on waiting for commands
    cmd = ["setpriv", "--pdeathsig", "KILL", "exiftool", "-stay_open", "True", "-@", "-"]
    try:
        return subprocess.Popen(cmd, stdin=pipe, stdout=pipe, stderr=pipe, bufsize=0)
    except OSError as e:
        raise ExiftoolError(type(e).__name__) from e


def _ask(args: list[str], seconds: float, output: int, memory: int) -> tuple[int, bytes, bytes]:
    """One command of the kept process: (exit code, stdout, stderr)."""
    proc = getattr(_own, "kept", None)
    if proc is None or proc.poll() is not None:  # the second: ended by someone else since
        rest()
        proc = _own.kept = _start()
    assert proc.stdin and proc.stdout and proc.stderr
    _, most = resource.prlimit(proc.pid, resource.RLIMIT_AS)
    resource.prlimit(proc.pid, resource.RLIMIT_AS, (memory, most))
    n, end = next(_numbers), time.monotonic() + seconds
    # the number keeps a text in a file from passing for the end of the answer
    marks = {proc.stdout: f"{{ready{n}}}\n".encode(), proc.stderr: f"ready{n}\n".encode()}
    got = dict.fromkeys(marks, b"")
    lines = [*args, "-echo4", f"${{status}}ready{n}", f"-execute{n}"]
    with contextlib.suppress(BrokenPipeError):  # it ended: seen below
        proc.stdin.write("".join(f"{line}\n" for line in lines).encode())
    with selectors.DefaultSelector() as ready:
        for pipe in marks:
            ready.register(pipe, selectors.EVENT_READ)
        while ready.get_map():
            for key, _ in ready.select(max(0.0, end - time.monotonic())):
                stream: Any = key.fileobj
                got[stream] += (more := stream.read(1 << 16))
                if not more or got[stream].endswith(marks[stream]):
                    ready.unregister(stream)
            if time.monotonic() > end or max(map(len, got.values())) > output:
                rest()
                raise ExiftoolError("stopped")
    out, err = (got[pipe].removesuffix(mark) for pipe, mark in marks.items())
    if not all(got[pipe].endswith(mark) for pipe, mark in marks.items()):
        code = proc.wait()  # it ended itself, as without memory
        rest()
        return code, out, err
    if int(Path(f"/proc/{proc.pid}/statm").read_text().split()[0]) * resource.getpagesize() > WORN:
        rest()
    return int(err[-1:]), out, err[:-1]


def run(
    *args: str, seconds: float = SECONDS, output: int = OUTPUT, memory: int | None = None
) -> tuple[int, str, str]:
    """(exit code, stdout, stderr)."""
    if getattr(_own, "keeping", False) and not any(NOT_A_LINE.search(a) for a in args):
        code, out, err = _kept_run(args, seconds, output, memory or MEMORY)
    else:
        code, out, err = _single_run(args, seconds, output, memory or MEMORY)
    # without memory it ends itself: exit code 1 and no answer
    if code < 0 or max(len(out), len(err)) > output:
        raise ExiftoolError("stopped")
    return code, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _kept_run(
    args: tuple[str, ...], seconds: float, output: int, memory: int
) -> tuple[int, bytes, bytes]:
    worst, texts = 0, (b"", b"")
    commands = [
        list(part) for more, part in itertools.groupby(args, "-execute".__ne__) if more
    ]  # each would answer with a mark of its own
    for command in commands:
        code, out, err = _ask(command, seconds, output, memory)
        texts = texts[0] + out, texts[1] + err
        if code:
            worst = code
            if getattr(_own, "kept", None) is None:
                break
    return worst, *texts


def _single_run(
    args: tuple[str, ...], seconds: float, output: int, memory: int
) -> tuple[int, bytes, bytes]:
    pipe = subprocess.PIPE
    out: list[bytes] = [b"", b""]

    def drain(i: int, stream: IO[bytes]) -> None:
        out[i] = stream.read(output + 1)
        if len(out[i]) > output:
            proc.kill()

    try:
        with subprocess.Popen(
            ["exiftool", *args], stdin=subprocess.DEVNULL, stdout=pipe, stderr=pipe
        ) as proc:
            assert proc.stdout is not None and proc.stderr is not None
            late = threading.Timer(seconds, proc.kill)
            errors = threading.Thread(target=drain, args=(1, proc.stderr))
            try:
                late.start()
                errors.start()
                resource.prlimit(proc.pid, resource.RLIMIT_AS, (memory,) * 2)
                drain(0, proc.stdout)
                errors.join()
                code = proc.wait()
            finally:
                proc.kill()
                late.cancel()
    except OSError as e:
        raise ExiftoolError(type(e).__name__) from e
    return code, out[0], out[1]
