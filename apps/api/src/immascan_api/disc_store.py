"""The files of a disc in data/discs/<id>/: `image.bin` (sparse, the disc's full size), `map.json`
(which sectors are in it) and `info.json` (what the reader said about the disc, for the indexer).

The sectors of a Video CD's films hold more than 2048 bytes. With `films` in the disc's info their
content is behind the image, in the same file (`film_at`), and "good" speaks of that; without it
they are zeros marked good. `SectorMap.forget` is for the change from one to the other only.

The map is the only record of what was recovered. A range becomes good after its bytes are fsynced
into the image, and good never changes again: neither its state nor its bytes. The map is replaced
by a rename, so a crash leaves the previous one, which at worst claims too little."""

import errno
import hashlib
import json
import os
import shutil
import threading
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from functools import lru_cache
from itertools import accumulate
from pathlib import Path
from typing import Any, Literal, NamedTuple

from sqlalchemy.exc import OperationalError

SECTOR = 2048
FILM = 2324  # bytes of a film sector
CELLS = 200  # of the strip the UI draws
PROBES, CHECK_SECTORS = 64, 16
SYSTEM_AREA = 16  # sectors at the start of a data track that belong to no file system
RANK = {"unread": 0, "skipped": 1, "bad": 2, "good": 3}
WORST = {"good": 0, "unread": 1, "skipped": 2, "bad": 3}

type Range = tuple[int, int, str]  # first sector, count, state

_locks: dict[str, threading.Lock] = {}


def lock(disc_id: str) -> threading.Lock:
    """Held for every change to a disc: its files and what is wanted of it. One process only (see
    `agents.Pairing`); the index job needs none, it reads one map and bytes that never change."""
    return _locks.setdefault(disc_id, threading.Lock())


def _merged(ranges: Iterable[Range]) -> list[Range]:
    out: list[Range] = []
    for lba, count, state in ranges:
        if not count:
            continue
        if out and out[-1][2] == state:
            out[-1] = (out[-1][0], out[-1][1] + count, state)
        else:
            out.append((lba, count, state))
    return out


class SectorMap:
    """Sorted, merged ranges that cover the whole disc."""

    def __init__(self, sectors: int, ranges: list[Range] | None = None) -> None:
        self.sectors = sectors
        self.ranges: list[Range] = [(0, sectors, "unread")] if ranges is None else ranges

    @classmethod
    def parse(cls, raw: bytes, sectors: int) -> SectorMap:
        """ValueError unless it is a whole map of a disc of `sectors`."""
        try:
            doc = json.loads(raw)
            end, ranges = 0, []
            for lba, count, state in doc["ranges"]:
                if lba != end or count < 1 or state not in RANK:
                    raise ValueError("damaged sector map")
                end += count
                ranges.append((lba, count, state))
            head = (doc["v"], doc["sector_bytes"], doc["sectors"], end)
        except (KeyError, TypeError) as e:
            raise ValueError("damaged sector map") from e
        if head != (1, SECTOR, sectors, sectors):
            raise ValueError("damaged sector map")
        return cls(sectors, ranges)

    def json(self) -> dict[str, Any]:
        return {"v": 1, "sector_bytes": SECTOR, "sectors": self.sectors, "ranges": self.ranges}

    def _span(self, lba: int, count: int) -> tuple[int, int]:
        """`ranges[i:j]` overlap this one; ValueError when it is not on the disc."""
        if not (count > 0 and 0 <= lba <= self.sectors - count):
            raise ValueError("not on the disc")
        i = bisect_right(self.ranges, lba, key=lambda r: r[0]) - 1
        return i, bisect_left(self.ranges, lba + count, key=lambda r: r[0])

    def mark(self, lba: int, count: int, state: str) -> None:
        """Raise the range to `state`; what ranks higher already stays."""
        i, j = self._span(lba, count)
        parts: list[Range] = []
        for start, n, old in self.ranges[i:j]:
            a, b = max(start, lba), min(start + n, lba + count)
            higher = max(old, state, key=RANK.__getitem__)
            parts += [(start, a - start, old), (a, b - a, higher), (b, start + n - b, old)]
        lo, hi = max(i - 1, 0), j + 1  # the neighbours may join
        self.ranges[lo:hi] = _merged([*self.ranges[lo:i], *parts, *self.ranges[j:hi]])

    def forget(self, lba: int, count: int) -> None:
        """Back to unread, also what is good: only for sectors whose bytes the image never had."""
        i, j = self._span(lba, count)
        (first, _, a), (last, n, b) = self.ranges[i], self.ranges[j - 1]
        end = lba + count
        parts = [(first, lba - first, a), (lba, count, "unread"), (end, last + n - end, b)]
        self.ranges = _merged([*self.ranges[:i], *parts, *self.ranges[j:]])

    def missing(self, lba: int, count: int) -> list[tuple[int, int]]:
        """The parts of the range that are not good yet: (first sector, count)."""
        i, j = self._span(lba, count)
        cut = (
            (max(start, lba), min(start + n, lba + count))
            for start, n, state in self.ranges[i:j]
            if state != "good"
        )
        return [(a, b - a) for a, b in cut]

    def retry(self) -> None:
        self.ranges = _merged((a, n, "skipped" if s == "bad" else s) for a, n, s in self.ranges)

    def count(self, state: str) -> int:
        return sum(n for _, n, s in self.ranges if s == state)


def strip(m: SectorMap, cells: int = CELLS) -> list[str]:
    """The map as `cells` equal pieces, each showing the worst state in it."""
    out = ["good"] * cells
    for lba, count, state in m.ranges:
        if state == "good":
            continue
        for c in range(lba * cells // m.sectors, ((lba + count) * cells - 1) // m.sectors + 1):
            out[c] = max(out[c], state, key=WORST.__getitem__)
    return out


def film_tracks(info: dict[str, Any]) -> list[dict[str, Any]]:
    return [t for t in info.get("tracks", []) if t["kind"] == "video_cd"]


def films(info: dict[str, Any]) -> Literal["none", "missing", "taken"]:
    """`missing`: the disc has films, but they were not taken; `taken` says nothing about how much
    of them could be read, that is in the map."""
    if not film_tracks(info):
        return "none"
    return "taken" if info.get("films") else "missing"


def film_at(sectors: int, lba: int) -> int:
    """Where the content of a film sector is in `image.bin`."""
    return sectors * SECTOR + lba * FILM


def folder(data: Path, disc_id: str) -> Path:
    return data / "discs" / disc_id


def image(data: Path, disc_id: str) -> Path:
    return folder(data, disc_id) / "image.bin"


def free(data: Path) -> int:
    return shutil.disk_usage(data).free


def is_full(e: BaseException) -> bool:
    if isinstance(e, OperationalError):
        return "disk is full" in str(e)
    return isinstance(e, OSError) and e.errno in (errno.ENOSPC, errno.EDQUOT)


def sync(path: Path) -> None:
    """A file's bytes, or a folder's names, are on the disk after this."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def image_bytes(data: Path, disc_id: str) -> int:
    """What the sparse image takes on this disk."""
    try:
        return image(data, disc_id).stat().st_blocks * 512
    except FileNotFoundError:
        return 0


def _replace(path: Path, doc: Any) -> None:
    part = path.with_name(path.name + ".part")
    with part.open("w") as f:
        json.dump(doc, f, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    part.replace(path)


def load_map(data: Path, disc_id: str, sectors: int) -> SectorMap:
    """All unread when nothing was read yet; ValueError when the file is damaged."""
    try:
        raw = (folder(data, disc_id) / "map.json").read_bytes()
    except FileNotFoundError:
        return SectorMap(sectors)
    return SectorMap.parse(raw, sectors)


def save_map(data: Path, disc_id: str, m: SectorMap) -> None:
    _replace(folder(data, disc_id) / "map.json", m.json())


def prepare(
    data: Path, disc_id: str, info: dict[str, Any], sectors: int, m: SectorMap | None = None
) -> None:
    """The folder, the empty image and `info.json`, before the first sector. A changed map goes in
    between: cut off there, it claims too little of an image that still counts as without films."""
    path = image(data, disc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        (path.parent / "map.json").unlink(missing_ok=True)  # it would vouch for lost bytes
    size = film_at(sectors, sectors) if info.get("films") else sectors * SECTOR
    with path.open("ab") as f:
        if f.seek(0, os.SEEK_END) < size:  # new, now with films, or a crash came before this line
            f.truncate(size)
    if m:
        save_map(data, disc_id, m)
    _replace(path.parent / "info.json", info)


def holds_content(data: Path, disc_id: str, m: SectorMap, track: dict[str, Any]) -> bool:
    """Whether any good sector of the track has a byte that is not zero."""
    first, last = track["lba"], track["lba"] + track["sectors"]
    good = [(max(a, first), min(a + n, last)) for a, n, state in m.ranges if state == "good"]
    if not (good := [r for r in good if r[0] < r[1]]):
        return False
    with image(data, disc_id).open("rb", buffering=0) as f:
        for at, end in ((a * SECTOR, b * SECTOR) for a, b in good):
            while at < end:
                try:
                    at = os.lseek(f.fileno(), at, os.SEEK_DATA)
                except OSError as e:
                    if e.errno != errno.ENXIO:
                        raise
                    return False  # only a hole up to the end of the file
                piece = os.pread(f.fileno(), min(1 << 20, max(end - at, 0)), at)
                if piece != bytes(len(piece)):
                    return True
                at += len(piece) or 1
    return False


def write(
    data: Path, disc_id: str, sectors: int, lba: int, body: bytes | bytearray, unit: int = SECTOR
) -> None:
    """Store whole sectors read at `lba`: image, fsync, then the map. Sectors that are good
    already are left alone. Never creates the image: a late chunk of a deleted disc fails.
    `unit` is FILM for sectors of a film."""
    m = load_map(data, disc_id, sectors)
    count = len(body) // unit
    first = film_at(sectors, lba) if unit == FILM else lba * SECTOR
    view = memoryview(body)
    fd = os.open(image(data, disc_id), os.O_WRONLY)
    try:
        for start, n in m.missing(lba, count):
            at, end = (start - lba) * unit, (start - lba + n) * unit
            while at < end:
                at += os.pwrite(fd, view[at:end], first + at)
        os.fsync(fd)
    finally:
        os.close(fd)
    m.mark(lba, count, "good")
    save_map(data, disc_id, m)


def mark(data: Path, disc_id: str, sectors: int, ranges: Sequence[Range]) -> None:
    m = load_map(data, disc_id, sectors)
    for r in ranges:
        m.mark(*r)
    save_map(data, disc_id, m)


def delete(data: Path, disc_id: str) -> None:
    """The map goes first: cut off half-way, no map vouches for an image that is gone."""
    path = folder(data, disc_id)
    if path.is_dir():
        (path / "map.json").unlink(missing_ok=True)
        shutil.rmtree(path)


def outside(lba: int, count: int, track: dict[str, Any]) -> list[tuple[int, int]]:
    """The parts of the range before and behind the track."""
    end, first, last = lba + count, track["lba"], track["lba"] + track["sectors"]
    cut = ((lba, min(end, first)), (max(lba, last), end)) if first < last else ((lba, end),)
    return [(a, b - a) for a, b in cut if a < b]


def check_ranges(
    data: Path, disc_id: str, m: SectorMap, tracks: list[dict[str, Any]]
) -> list[dict[str, int | str]]:
    """Up to three good ranges, far apart, that a reader compares with the disc in its drive
    before it adds to this image. Not from the start of a data track if there is anything else: on
    a Video CD that is padding, which a damaged disc gives differently at every read. Never from a
    film: a data read gives zeros there, and film sectors differ from read to read."""
    good = [(lba, n) for lba, n, state in m.ranges if state == "good"]
    for t in film_tracks({"tracks": tracks}):
        good = [part for r in good for part in outside(*r, t)]
    spans = [
        (t["lba"] + SYSTEM_AREA, t["lba"] + t["sectors"]) for t in tracks if t["kind"] == "data"
    ]
    cut = ((max(lba, a), min(lba + n, b)) for lba, n in good for a, b in spans)
    files = [(a, b - a) for a, b in cut if a < b]
    return _checks(data, disc_id, files) or _checks(data, disc_id, good)


def _checks(data: Path, disc_id: str, good: list[tuple[int, int]]) -> list[dict[str, int | str]]:
    """Blocks of one repeated byte look the same on any disc."""
    ends = list(accumulate(n for _, n in good))
    if not ends:
        return []
    checks: list[dict[str, int | str]] = []
    with image(data, disc_id).open("rb") as f:
        for nth in sorted({ends[-1] * probe // PROBES for probe in range(PROBES)}):
            i = bisect_right(ends, nth)
            lba, n = good[i]
            skip = nth - (ends[i] - n)
            count = min(CHECK_SECTORS, n - skip)
            f.seek((lba + skip) * SECTOR)
            block = f.read(count * SECTOR)
            if block.count(block[:1]) != len(block):
                digest = hashlib.sha256(block).hexdigest()
                checks.append({"lba": lba + skip, "count": count, "sha256": digest})
    return [checks[i] for i in sorted({0, len(checks) // 2, len(checks) - 1})] if checks else []


class Summary(NamedTuple):
    good: int
    bad: int
    left: int  # unread or skipped: another read goes on there
    strip: list[str]


@lru_cache(maxsize=256)
def _summary(data: Path, disc_id: str, sectors: int, _version: tuple[int, ...]) -> Summary:
    m = load_map(data, disc_id, sectors)
    good, bad = m.count("good"), m.count("bad")
    return Summary(good, bad, sectors - good - bad, strip(m))


def summary(data: Path, disc_id: str, sectors: int) -> Summary:
    """For the disc list, which is polled every second: parsed again only after a change."""
    try:
        st = (folder(data, disc_id) / "map.json").stat()
    except FileNotFoundError:
        return Summary(0, 0, sectors, ["unread"] * CELLS)
    return _summary(data, disc_id, sectors, (st.st_ino, st.st_mtime_ns, st.st_size))
