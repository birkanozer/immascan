"""The photo files of a disc (m36): decoding them safely, their tags, and which copy is whole.
They come from strangers, so all of it is bounded."""

import contextlib
import json
import os
import re
import select
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import IO, Any, get_args

from immascan_api import exiftool, lowmem
from immascan_api.decode import PIXEL_LIMIT, Format, Unusable
from immascan_api.disc_files import Spans
from immascan_api.jobs import JobError

# --- the first decode ---

DECODE_SECONDS = 300.0  # for one file; a Pi Zero needs over a minute for the largest
POLL_SECONDS = 0.5
ANSWER = 4096  # bytes, more than any


@dataclass(frozen=True)
class Picture:
    format: Format  # of the file as it was
    width: int  # as stored, before its turn
    height: int
    orientation: int  # 1-8


class _Died(Exception):
    """The child is gone; the exit code."""


class Killed(Exception):
    """Something outside ended the child, twice: the machine has no memory left. Says nothing
    about the file."""


class Decoder:
    """The process that decodes the files of an import (`decode.py`), started when it is needed
    and again after it died. It gets no variable of ours, no open file, and is told where to write.
    Whoever makes one calls `stop`."""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.proc: subprocess.Popen[bytes] | None = None

    def stop(self) -> None:
        if self.proc is not None:
            self.proc.kill()
            with self.proc:  # closes the pipes and waits
                self.proc = None

    def picture(
        self, raw: Path, png: Path, preview: Path, waiting: Callable[[], None] = lambda: None
    ) -> Picture:
        """Writes the preview, and before it `png` when the file is a BMP or GIF. Raises Unusable,
        whatever the file does to the child; Killed; OSError when the disk is full. `waiting` is
        called twice a second and may raise to end it."""
        ask = json.dumps([str(raw), str(png), str(preview)]).encode() + b"\n"
        killed = False
        while True:
            used = self.proc is not None
            try:
                answer = self._ask(ask, waiting)
                again = answer.get("again")
            except _Died as e:
                if e.args[0] == -signal.SIGKILL:
                    if killed:
                        raise Killed from e
                    killed = True
                    continue
                # a library that ends the process when it gets no memory
                ended = e.args[0] in (-signal.SIGABRT, -signal.SIGTRAP)
                if not ended or not used:
                    raise Unusable("too_large" if ended else "unreadable") from e
                continue
            if not again or not used:
                break
            self.stop()  # it kept memory of files before; a new one has the whole room
        if number := answer.get("errno"):
            raise OSError(number, os.strerror(number))
        if (why := answer.get("error")) is not None:
            raise Unusable(why if why in ("too_large", "animated") else "unreadable")
        found = [answer.get(k) for k in ("format", "width", "height", "orientation")]
        fmt, *numbers = found
        # it may be the file that answers
        if fmt not in get_args(Format.__value__) or not all(type(n) is int for n in numbers):
            raise Unusable("unreadable")
        shot = Picture(*found)  # type: ignore[arg-type]
        fits = min(shot.width, shot.height) > 0 and shot.width * shot.height <= PIXEL_LIMIT
        if not fits or shot.orientation not in range(1, 9):
            raise Unusable("unreadable")
        return shot

    def _start(self, waiting: Callable[[], None]) -> subprocess.Popen[bytes]:
        low = lowmem.active()
        env = lowmem.ENV | {
            "IMMASCAN_LOW_MEMORY": str(int(low)),
            # as many as decode in the app, else the verdict says nothing about it; 0: one per core
            "VIPS_CONCURRENCY": os.environ.get("VIPS_CONCURRENCY", "1" if low else "0"),
            "VIPS_DISC_THRESHOLD": "100g",  # no temporary files: held in memory, where it counts
            "TMPDIR": str(self.work),
        }
        self.proc = subprocess.Popen(
            # -P: not even an `import` finds a file in the work folder
            [sys.executable, "-P", "-m", "immascan_api.decode", str(os.getpid())],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, cwd=self.work, bufsize=0,
        )  # fmt: skip
        try:
            self._answer(self.proc, waiting)
        except (_Died, Unusable) as e:  # no file had a part in this
            raise JobError("worker_crashed") from e
        return self.proc

    def _ask(self, ask: bytes, waiting: Callable[[], None]) -> dict[str, Any]:
        proc = self.proc or self._start(waiting)
        assert proc.stdin is not None
        with contextlib.suppress(BrokenPipeError):  # the exit code says why
            proc.stdin.write(ask)
        return self._answer(proc, waiting)

    def _answer(self, proc: subprocess.Popen[bytes], waiting: Callable[[], None]) -> dict[str, Any]:
        assert proc.stdout is not None
        fd, line, end = proc.stdout.fileno(), b"", time.monotonic() + DECODE_SECONDS
        ready = select.poll()
        ready.register(fd, select.POLLIN)
        while not line.endswith(b"\n"):
            if ready.poll(POLL_SECONDS * 1000):
                if not (more := os.read(fd, ANSWER)):
                    code = proc.wait()
                    self.stop()
                    raise _Died(code)
                line += more
            else:
                waiting()
            if len(line) > ANSWER or time.monotonic() > end:
                self.stop()
                raise Unusable("too_large")
        try:
            answer = json.loads(line)
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            self.stop()
            raise Unusable("unreadable")
        return answer


# --- tags ---


@dataclass(frozen=True)
class Tags:
    taken_at: str | None = None  # local, YYYY-MM-DDTHH:MM:SS
    camera: str | None = None
    lat: float | None = None
    lon: float | None = None


TAGS = (
    "IFD0:Make", "IFD0:Model", "EXIF:DateTimeOriginal",
    "Composite:GPSLatitude", "Composite:GPSLongitude",  # signed; none without N/S and E/W
)  # fmt: skip
# local time first: `CreateDate` is UTC from some cameras and local from others, and nothing says
# which
VIDEO_DATES = ("CreationDate", "DateTimeOriginal", "CreateDate")
VIDEO_TAGS = (
    "QuickTime:CreationDate", "DateTimeOriginal", "QuickTime:CreateDate", "Make", "Model",
    "Composite:GPSLatitude", "Composite:GPSLongitude",
)  # fmt: skip
DATE = re.compile(r"(\d{4}):(\d\d):(\d\d) (\d\d):(\d\d):(\d\d)", re.ASCII)
EXIFTOOL_SECONDS, EXIFTOOL_OUTPUT = 60, 1 << 20


def _exiftool(
    paths: list[Path], tags: tuple[str, ...] = TAGS, how: tuple[str, ...] = ("-fast2",)
) -> dict[str, dict[str, Any]] | None:
    """The answer per path as given, None when the call as a whole failed. Bounded in time,
    memory and output: a tag can be as large as the file that holds it."""
    args = ["-json", "-n", *how, "-charset", "filename=utf8"]
    args += [f"-{tag}" for tag in tags] + [str(p) for p in paths]
    try:
        _, out, _ = exiftool.run(*args, seconds=EXIFTOOL_SECONDS, output=EXIFTOOL_OUTPUT)
        # exit 1 is "one file had an error"; the others' answers are there. Numbers stay text.
        found = json.loads(out, parse_int=str, parse_float=str)
        return {str(doc["SourceFile"]): doc for doc in found}
    except exiftool.ExiftoolError, ValueError, TypeError, KeyError, RecursionError:
        return None


def doubtful(taken: str, newest: str | None, now: str) -> bool:
    """The camera's clock was probably wrong when it wrote `taken` (local, as in Tags): before
    1995, a clock that was never set (1 January, January 2000), or later than `newest` (the
    newest file date on the disc) or `now` (both ISO, UTC). A day of grace covers time zones."""
    date = datetime.fromisoformat(taken)
    if date.year < 1995 or (date.month == 1 and (date.day == 1 or date.year == 2000)):
        return True
    limits = [datetime.fromisoformat(d).replace(tzinfo=None) for d in (newest, now) if d]
    return date - timedelta(days=1) > min(limits)


def _taken(value: object) -> str | None:
    if m := DATE.match(str(value)):
        try:
            return datetime(*map(int, m.groups())).isoformat()  # type: ignore[arg-type]
        except ValueError:  # 0000:00:00, or the 31st of February
            pass
    return None


def _camera(make: object, model: object) -> str | None:
    """Make and model, without the make where the model starts with it ("Canon", "KODAK")."""
    names = ["".join(c for c in str(v or "") if c.isprintable()).strip() for v in (make, model)]
    first = names[1].casefold().split()[:1]
    if first and first[0] in names[0].casefold().split():
        names[0] = ""
    return " ".join(names).strip()[:100] or None


def _place(lat: object, lon: object) -> tuple[float, float] | tuple[None, None]:
    try:
        a, b = float(str(lat)), float(str(lon))
    except ValueError:
        return None, None
    # 0, 0 is what a receiver without a fix writes
    return (a, b) if abs(a) <= 90 and abs(b) <= 180 and (a or b) else (None, None)


def read_tags(paths: list[Path], between: Callable[[], None] = lambda: None) -> dict[Path, Tags]:
    """The camera's tags of every path, in one exiftool call; empty Tags where nothing usable
    came back. Never raises for what is in a file. When it has to go file by file, which may take
    minutes, `between` is called before each and may raise to end it."""
    if not paths:
        return {}
    found = _exiftool(paths)
    if found is None and len(paths) > 1:  # one file broke it: the others keep their dates
        found = {}
        for path in paths:
            between()
            found |= _exiftool([path]) or {}
    return {path: _tags((found or {}).get(str(path), {}), ("DateTimeOriginal",)) for path in paths}


def _tags(doc: dict[str, Any], dates: tuple[str, ...]) -> Tags:
    taken = next((d for name in dates if (d := _taken(doc.get(name)))), None)
    place = _place(doc.get("GPSLatitude"), doc.get("GPSLongitude"))
    return Tags(taken, _camera(doc.get("Make"), doc.get("Model")), *place)


def read_video_tags(path: Path) -> Tags:
    """As `read_tags`, of a video: what its header or its first frames say. Not with -fast2, which
    leaves out what an MP4 has behind its pictures."""
    found = _exiftool([path], VIDEO_TAGS, ("-api", "largefilesupport=1")) or {}
    return _tags(found.get(str(path), {}), VIDEO_DATES)


# --- a damaged copy and a whole one ---


def completes(whole: Iterator[bytes], partial: Path, bad: Spans) -> bool:
    """`whole` is the file that `partial` was before it lost the ranges in `bad` (in order, as
    `disc_files.ordered` checks): same length, same bytes everywhere else."""
    with partial.open("rb") as f:
        return agrees(whole, f, bad) and not f.read(1)


def agrees(blocks: Iterator[bytes], f: IO[bytes], bad: Spans, at: int = 0) -> bool:
    """`f` has these bytes from `at` on, whatever is in its ranges `bad`."""
    f.seek(at)
    i = next((i for i, (start, n) in enumerate(bad) if start + n > at), len(bad))
    for block in blocks:
        ours, n = bytearray(f.read(len(block))), len(block)
        if len(ours) != n:
            return False
        while i < len(bad) and bad[i][0] < at + n:
            start, end = bad[i][0] - at, bad[i][0] + bad[i][1] - at
            a, b = max(start, 0), min(end, n)
            ours[a:b] = block[a:b]
            if end > n:
                break  # it goes on in the next block
            i += 1
        if ours != block:
            return False
        at += n
    return True
