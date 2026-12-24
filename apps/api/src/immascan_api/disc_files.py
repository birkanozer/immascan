"""The files of a disc (m35). `immascan-ripper index` reads the image and the map and says where
each file's bytes lie; nothing is copied out of the image. Downloads read those extents, with
zeros where a sector was never recovered.

The index comes from a damaged disc somebody else may have burned, so it is checked line by line,
and names are only made into paths for the zip (`entry_name`), never on this machine."""

import hashlib
import io
import json
import os
import re
import struct
import subprocess
import threading
import time
import zipfile
from collections.abc import Buffer, Iterator
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import IO, Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import Engine, String, cast, delete, exists, func, insert, select, update
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import disc_store, jobs
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine, new_id, now
from immascan_api.jobs import JobCancelled, JobError, JobLost
from immascan_api.models import Disc, DiscFile, Job, JobStatus

KINDS = {
    "photo": "jpg jpeg jpe png tif tiff bmp gif",
    "video": "vob mpg mpeg m2v dat avi mov mp4 m4v 3gp mts m2ts wmv asf vro mkv",
}
KIND = {ext: kind for kind, exts in KINDS.items() for ext in exts.split()}
BLOCK = 1 << 20
INDEX_SECONDS = 1800
MAX_FILES, MAX_LINE, MAX_OUTPUT = 1_000_000, 8 << 20, 256 << 20
INSERT_ROWS = 1000
HASH_ROWS = 200  # hashed per commit
MAX_HASH = 2 << 30  # a file is read for its hash in one go; a larger one gets none
HASH_BUDGET = 4  # times the image: what is hashed of one disc, whose entries may overlap
INDEX_WAIT = 2.0  # seconds the hash job sleeps before it looks again for the index
# names Windows keeps for devices, whatever the extension
DEVICE = re.compile(r"con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9¹²³]", re.IGNORECASE)
MAX_WARNINGS, WARNING = 32, re.compile(r"[a-z][a-z0-9_]{0,63}")

# a photo of which something was recovered; one that waits for its hash
HASHABLE = (DiscFile.kind == "photo", DiscFile.size > DiscFile.damaged_bytes)
TOO_LARGE_LOWMEM = "too_large_lowmem"  # an import error: perhaps not without low-memory mode
UNHASHED = (DiscFile.sha256.is_(None), DiscFile.import_error.is_(None))

type Spans = list[list[Any]]  # [offset, length]


# --- the index job ---


def run_indexer(folder: Path, out: Path) -> None:
    """The indexer's output in `out`, bounded in time and size."""
    cmd = [str(Settings.from_env().ripper_bin), "index"]
    cmd += [str(folder / name) for name in ("image.bin", "map.json", "info.json")]
    total = 0
    with out.open("wb") as f:  # first: if it fails, no process and no timer is left behind
        try:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
        except OSError as e:
            raise JobError("indexer_missing") from e
        with proc:
            assert proc.stdout is not None
            timer = threading.Timer(INDEX_SECONDS, proc.kill)
            timer.start()
            try:
                while piece := proc.stdout.read(1 << 16):
                    total += len(piece)
                    if total > MAX_OUTPUT:
                        raise JobError("index_invalid")
                    f.write(piece)
                code = proc.wait()
            finally:
                proc.kill()
                timer.cancel()
    if code:
        raise JobError("index_failed")


def lengths(value: Spans) -> int:
    return sum(n for _, n in value)


def spans(value: Any, limit: int) -> Spans:
    """`[[offset, length], …]`, all inside `limit`; ValueError otherwise."""
    for offset, length in value:
        if type(offset) is not int or type(length) is not int:
            raise ValueError("not a span")
        if length < 0 or not 0 <= offset <= limit - length:
            raise ValueError("span out of bounds")
    return list(value)


def extents_of(value: Any, limit: int) -> Spans:
    """Like `spans`; an offset of null is a hole: zeros that are nowhere in the image."""
    spans([[0 if offset is None else offset, length] for offset, length in value], limit)
    return list(value)


def ordered(value: Spans) -> Spans:
    if any(a + n > b for (a, n), (b, _) in pairwise(value)):
        raise ValueError("not in order")
    return value


def when(value: Any) -> str | None:
    """In UTC."""
    try:
        date = datetime.fromisoformat(value)
        return (date.astimezone(UTC) if date.tzinfo else date.replace(tzinfo=UTC)).isoformat()
    except (
        OverflowError,
        TypeError,
        ValueError,
    ):  # a date of a damaged directory entry is no reason to stop
        return None


def row(doc: dict[str, Any], image_bytes: int) -> dict[str, Any]:
    path, size = doc["path"], doc["size"]
    if type(path) is not str or not 0 < len(path) <= 4096 or type(size) is not int or size < 0:
        raise ValueError("not a file")
    extents, bad = extents_of(doc["extents"], image_bytes), ordered(spans(doc["bad"], size))
    if lengths(extents) > size:
        raise ValueError("more bytes than the file has")
    if size > image_bytes:  # a damaged entry: no file is larger than its disc
        size = image_bytes
        bad = [[a, min(n, size - a)] for a, n in bad if a < size]
        if lengths(extents) > size:
            raise ValueError("more bytes than the disc has")
    if type(carved := doc.get("carved", False)) is not bool:
        raise ValueError("not a flag")
    name = path.encode("utf-8", "replace").decode()  # JSON can smuggle half a surrogate pair
    kind = KIND.get(name.rpartition(".")[2].lower(), "other")
    if re.split(r"[\\/]", name)[-1].startswith("._"):  # a Mac side file: no picture inside
        kind = "other"
    return {
        "path": name,
        "size": size,
        "mtime": when(doc.get("mtime")),
        "kind": kind,
        "extents": extents,
        "bad": bad,
        "damaged_bytes": lengths(bad),
        "carved": carved,
    }


def warnings_of(value: Any) -> list[str]:
    codes = list(dict.fromkeys(value))
    if len(codes) > MAX_WARNINGS or not all(WARNING.fullmatch(c) for c in codes):
        raise ValueError("not warning codes")
    return codes


def rows(manifest: Path, image_bytes: int, warnings: list[str]) -> Iterator[dict[str, Any]]:
    """The files of a manifest, and into `warnings` the codes of its end line. JobError
    `index_invalid` when it breaks its rules anywhere."""
    try:
        with manifest.open("rb") as f:
            for n, line in enumerate(iter(lambda: f.readline(MAX_LINE + 1), b"")):
                if len(line) > MAX_LINE or n > MAX_FILES:
                    raise ValueError("too much")
                doc: dict[str, Any] = json.loads(line)
                if doc.get("end") is True:
                    if f.read(1):
                        raise ValueError("lines after the end")
                    warnings += warnings_of(doc["warnings"])
                    return
                yield row(doc, image_bytes)
        raise ValueError("cut off")
    except (AttributeError, KeyError, RecursionError, TypeError, ValueError) as e:
        raise JobError("index_invalid") from e


def overtaken(db: Session, payload: dict[str, Any]) -> bool:
    """A later job of the same disc is done: it saw a later map."""
    if (job := payload.get("_job")) is None:
        return False
    later = select(Job.id).where(
        Job.kind == "disc_index",
        Job.payload["disc_id"].as_string() == payload["disc_id"],
        Job.id > job[0],
        Job.status == JobStatus.DONE,
    )
    return db.scalar(later.limit(1)) is not None


def fingerprint(*what: Any) -> bytes:
    """32 bytes that are equal for equal values: rows are compared without holding their lists."""
    return hashlib.sha256(json.dumps(what).encode()).digest()


def queue_hash(db: Session, disc_id: str) -> None:
    """A `disc_hash` job for the disc unless one waits: it reads the rows only when it runs."""
    waiting = select(Job.id).where(
        Job.kind == "disc_hash",
        Job.payload["disc_id"].as_string() == disc_id,
        Job.status == JobStatus.QUEUED,
    )
    if db.scalar(waiting.limit(1)) is None:
        db.add(Job(kind="disc_hash", payload={"disc_id": disc_id}))


def queue_missing_hashes(engine: Engine) -> None:
    """At start: a hash job for each disc with photos that wait for one and no job that will see
    to it. Discs read before m36 have none, and a cancelled or failed job left its rest."""
    coming = select(Job.payload["disc_id"].as_string()).where(
        Job.kind.in_(("disc_index", "disc_hash")),  # an index queues the hash job itself
        Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
    )
    rest = exists().where(DiscFile.disc_id == Disc.id, *HASHABLE, *UNHASHED)
    with Session(engine) as db, db.begin():
        for disc_id in db.scalars(select(Disc.id).where(rest, Disc.id.not_in(coming))).all():
            queue_hash(db, disc_id)


def index_job(payload: dict[str, Any]) -> None:
    """Job handler: replaces the disc's file list."""
    settings, disc_id = Settings.from_env(), payload["disc_id"]
    folder = disc_store.folder(settings.data, disc_id)
    if not disc_store.image(settings.data, disc_id).is_file():
        return  # deleted since
    engine = make_engine(settings.data / "immascan.db")
    # a name per job: two may run at once
    manifest = folder / f"index-{payload.get('_job', ['direct'])[0]}.part"
    try:
        run_indexer(folder, manifest)
        image_bytes = disc_store.image(settings.data, disc_id).stat().st_size
        warnings: list[str] = []
        counts = {"photo": 0, "video": 0, "other": 0, "damaged": 0, "lost": 0}
        for r in rows(manifest, image_bytes, warnings):  # all of it is valid before the first write
            counts[r["kind"]] += 1
            counts["damaged"] += r["damaged_bytes"] > 0
            counts["lost"] += 0 < r["size"] <= r["damaged_bytes"]
        with Session(engine) as db, db.begin():
            if not jobs.complete(db, payload):  # done with this commit, so `overtaken` sees it
                raise JobLost("job_lost")
            if overtaken(db, payload):
                return
            # shortcut: the write lock is held for all rows (about a second per 50,000 files),
            # insert in steps under a generation number if discs ever hold far more
            stmt = select(
                DiscFile.path,
                DiscFile.extents,
                DiscFile.bad,
                DiscFile.sha256,
                DiscFile.import_error,
            ).where(
                DiscFile.disc_id == disc_id,
                DiscFile.sha256.is_not(None) | DiscFile.import_error.is_not(None),
            )
            # shortcut: this and the hash job's `digests` take about 300 bytes a row, 300 MB at
            # MAX_FILES; keep them in a table if a Pi ever meets such a disc
            kept = {
                fingerprint(f.path, f.extents, f.bad): (f.sha256, f.import_error)
                for f in db.execute(stmt.execution_options(yield_per=INSERT_ROWS))
            }
            db.execute(delete(DiscFile).where(DiscFile.disc_id == disc_id))
            if (disc := db.get(Disc, disc_id)) is None:
                return
            batch: list[dict[str, Any]] = []
            for r in rows(manifest, image_bytes, []):
                key = fingerprint(r["path"], r["extents"], r["bad"])
                sha256, error = kept.get(key, (None, None))
                own = {"id": new_id(), "disc_id": disc_id}
                batch.append(r | own | {"sha256": sha256, "import_error": error})
                if len(batch) == INSERT_ROWS:
                    db.execute(insert(DiscFile), batch)
                    batch = []
            if batch:
                db.execute(insert(DiscFile), batch)
            disc.counts, disc.warnings, disc.indexed_at = counts, warnings, now()
            if disc.last_error == "index_failed":
                disc.last_error = None
            queue_hash(db, disc_id)
    except FileNotFoundError, JobError:
        if folder.exists():  # else the disc was deleted meanwhile
            raise
    finally:
        manifest.unlink(missing_ok=True)
        engine.dispose()


def index_failed(db: Session, payload: dict[str, Any]) -> None:
    disc = db.get(Disc, payload["disc_id"])
    if disc is not None and disc.last_error is None:  # why the read ended matters more
        disc.last_error = "index_failed"


jobs.HANDLERS["disc_index"] = index_job
jobs.ON_FAIL["disc_index"] = index_failed


# --- the hash job ---


def digest_of(
    image: IO[bytes],
    extents: Spans,
    bad: Spans,
    size: int,
    path: Path,
    payload: dict[str, Any],
    fraction: float,
    end: float | None,
) -> str | None:
    """The sha256 of a file, or None when `end` passed before the file did. Raises when the disc
    was deleted or the job is not this run's any more."""
    digest, done = hashlib.sha256(), 0
    for block in content(image, extents, bad, size):
        digest.update(block)
        done += len(block)
        if not path.is_file():
            raise FileNotFoundError(path)
        if not jobs.report(payload, fraction):
            raise JobCancelled("cancelled")
        if end is not None and done < size and time.monotonic() >= end:
            return None
    return digest.hexdigest()


def hash_job(payload: dict[str, Any]) -> None:
    """Job handler: the sha256 of every photo file of the disc that has none and of which
    something was recovered, a slice at a time. Equal rows are read once. A file over `MAX_HASH`,
    or one that would take the disc over its budget, gets `too_large` instead."""
    settings, disc_id = Settings.from_env(), payload["disc_id"]
    # an index replaces the rows; an older hash job of the disc would spend the same budget
    ahead = Job.kind == "disc_index"
    if job := payload.get("_job"):
        ahead |= (Job.kind == "disc_hash") & (Job.id < job[0])
    wait_for = select(Job.id).where(
        ahead,
        Job.payload["disc_id"].as_string() == disc_id,
        Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
    )
    photos, waiting = (DiscFile.disc_id == disc_id, *HASHABLE), UNHASHED
    # the JSON as its stored text: equal lists are equal strings, to compare rows by
    bytes_of = (
        cast(DiscFile.extents, String).label("extents"),
        cast(DiscFile.bad, String).label("bad"),
        DiscFile.size,
    )
    todo = (
        select(DiscFile.id, *bytes_of)
        .where(*photos, *waiting)
        .order_by(DiscFile.id)
        .limit(HASH_ROWS)
    )
    engine = make_engine(settings.data / "immascan.db")
    try:
        with Session(engine) as db:
            busy = db.scalar(wait_for.limit(1)) is not None
        if busy:
            time.sleep(INDEX_WAIT)
            raise jobs.Again
        path = disc_store.image(settings.data, disc_id)
        with path.open("rb") as image:
            budget = HASH_BUDGET * os.fstat(image.fileno()).st_size
            # what the rows already say was hashed: no slice, restart or re-index reads it again
            # or forgets that it counts against the budget
            hashed = select(*bytes_of, DiscFile.sha256).where(
                DiscFile.disc_id == disc_id, DiscFile.sha256.is_not(None)
            )
            with Session(engine) as db:
                digests = {
                    (fingerprint(f.extents, f.bad), f.size): f.sha256
                    for f in db.execute(hashed.execution_options(yield_per=HASH_ROWS))
                }
                total = db.scalar(select(func.count()).where(*photos)) or 0
                left = db.scalar(select(func.count()).where(*photos, *waiting)) or 0
            spent = sum(size for _, size in digests)
            end = time.monotonic() + jobs.SLICE_SECONDS  # after the loading: a slice gets on
            first, after = True, ""  # `first`: no file read in this slice yet
            while True:
                with Session(engine) as db:
                    batch = db.execute(todo.where(DiscFile.id > after)).all()
                if not batch:
                    return
                found: list[tuple[str, dict[str, str]]] = []
                for f in batch:
                    key = (fingerprint(f.extents, f.bad), f.size)
                    if sha256 := digests.get(key):
                        values = {"sha256": sha256}
                    elif f.size > MAX_HASH or spent + f.size > budget:
                        values = {"import_error": "too_large"}
                    elif sha256 := digest_of(
                        image,
                        json.loads(f.extents),
                        json.loads(f.bad),
                        f.size,
                        path,
                        payload,
                        1 - left / max(total, 1),
                        None if first else end,
                    ):
                        values = {"sha256": sha256}
                        digests[key], spent, first = sha256, spent + f.size, False
                    else:
                        break  # the slice is over: this file starts the next one, and ends it
                    found.append((f.id, values))
                    left -= 1
                    if time.monotonic() >= end:
                        break
                after = batch[-1].id
                with Session(engine) as db, db.begin():
                    # one by one: a row that a delete or a later index removed is no error
                    for file_id, values in found:
                        db.execute(update(DiscFile).where(DiscFile.id == file_id).values(**values))
                if time.monotonic() >= end:
                    raise jobs.Again
    except FileNotFoundError:  # the disc was deleted
        return
    finally:
        engine.dispose()


# --- downloads ---


def content(image: IO[bytes], extents: Spans, bad: Spans, size: int) -> Iterator[bytes]:
    """The `size` bytes of a file: extents joined, zeros for holes, `bad` and a missing end."""
    at, i = 0, 0
    missing = size - lengths(extents)
    for offset, length in [*extents, [None, missing]]:
        while length:
            n = min(length, BLOCK)
            if offset is None:
                block = bytearray(n)
            else:
                image.seek(offset)
                block = bytearray(image.read(n))
                block += bytes(n - len(block))
                offset += n
            while i < len(bad) and bad[i][0] < at + n:
                end = bad[i][0] + bad[i][1]
                a, b = max(bad[i][0] - at, 0), min(end - at, n)
                block[a:b] = bytes(b - a)
                if end > at + n:
                    break  # it goes on in the next block
                i += 1
            yield bytes(block)
            at, length = at + n, length - n


def entry_name(path: str) -> str:
    """A relative path that is safe to unpack anywhere, Windows included."""
    parts = []
    for part in re.split(r"[\\/]", path):
        part = "".join(c for c in part if c.isprintable())
        part = re.sub(r'[<>:"|?*]', "_", part).rstrip(". ")  # Windows drops these at the end
        if DEVICE.fullmatch(part.partition(".")[0].rstrip()):
            part = f"_{part}"
        if part:  # it was not empty, "." or ".."
            parts.append(part)
    return "/".join(parts) or "_"


class Names:
    """Entry names, each given once; case is ignored, as Windows and macOS do."""

    def __init__(self) -> None:
        self._used: dict[str, int] = {}

    def unique(self, name: str) -> str:
        folder, slash, base = name.rpartition("/")
        dot = base.rfind(".") if base.rfind(".") > 0 else len(base)
        out = name
        while (key := out.casefold()) in self._used:
            self._used[name.casefold()] = n = self._used.get(name.casefold(), 1) + 1
            out = f"{folder}{slash}{base[:dot]} ({n}){base[dot:]}"
        self._used[key] = 1
        return out


class _Pipe(io.RawIOBase):
    """What the zip writer writes, until the download takes it."""

    def __init__(self) -> None:
        super().__init__()
        self.data = bytearray()

    def write(self, data: Buffer, /) -> int:
        before = len(self.data)
        self.data += data
        return len(self.data) - before

    def take(self) -> bytes:
        out = bytes(self.data)
        self.data.clear()
        return out


def _entry(name: str, size: int, mtime: str | None) -> zipfile.ZipInfo:
    date = datetime.fromisoformat(mtime) if mtime else datetime.min
    stamp = date.timetuple()[:6] if 1980 <= date.year <= 2107 else (1980, 1, 1, 0, 0, 0)
    entry = zipfile.ZipInfo(name, stamp)
    entry.file_size = size  # it decides on Zip64 before the first byte
    entry.external_attr = 0o644 << 16
    if mtime and -(1 << 31) <= (seconds := int(date.timestamp())) < 1 << 31:
        # unpackers read `stamp` as local time; the extended timestamp field is UTC
        entry.extra = struct.pack("<HHBl", 0x5455, 5, 1, seconds)
    return entry


def zip_stream(image: Path, files: list[Any]) -> Iterator[bytes]:
    """A stored zip of `files` (path, size, mtime, extents, bad, damaged_bytes)."""
    pipe, names, damaged = _Pipe(), Names(), []
    with image.open("rb") as img, zipfile.ZipFile(pipe, "w") as z:
        for f in files:
            name = names.unique(entry_name(f.path))
            if f.damaged_bytes:
                damaged.append(f"{name}\t{f.damaged_bytes} of {f.size} bytes lost\n")
            with z.open(_entry(name, f.size, f.mtime), "w") as w:
                for block in content(img, f.extents, f.bad, f.size):
                    w.write(block)
                    if len(pipe.data) >= BLOCK:
                        yield pipe.take()
        if damaged:
            z.writestr(names.unique("_damaged.txt"), "".join(damaged))
    yield pipe.take()


router = APIRouter(prefix="/api/discs", tags=["discs"], dependencies=[Depends(require_session)])
type Kind = Literal["photo", "video", "other"]


class DiscFileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    path: str
    size: int
    mtime: str | None
    kind: str
    damaged_bytes: int
    carved: bool
    import_error: str | None  # `trying` while it is imported; see models.DiscFile

    @field_validator("import_error")
    @classmethod
    def _one_code(cls, code: str | None) -> str | None:
        return "too_large" if code == TOO_LARGE_LOWMEM else code


class DiscFilePage(BaseModel):
    items: list[DiscFileOut]
    next_cursor: str | None


def _disc(db: Session, disc_id: str) -> Disc:
    if (disc := db.get(Disc, disc_id)) is None:
        raise HTTPException(404, "disc_not_found")
    return disc


def _image(db: Session, disc_id: str) -> tuple[Path, str]:
    """The image and a name for the download; 409 while there is nothing in it."""
    disc = _disc(db, disc_id)
    data = Settings.from_env().data
    path = disc_store.image(data, disc_id)
    try:
        read = path.is_file() and disc_store.summary(data, disc_id, disc.sectors).good > 0
    except ValueError:  # a damaged map: the image may be all that is left
        read = True
    if not read:
        raise HTTPException(409, "not_read")
    return path, entry_name((disc.label or "disc").replace("/", "_"))


def _headers(name: str) -> dict[str, str]:
    """Always a download, never shown: a disc can hold .html and .svg files."""
    plain = re.sub(r'[^ -~]|["\\%]', "_", name)  # headers are latin-1; browsers read the second
    return {
        "Content-Disposition": (
            f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"
        ),
        "X-Content-Type-Options": "nosniff",
    }


@router.get("/{disc_id}/files")
def list_files(
    disc_id: str,
    db: Db,
    kind: Kind | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> DiscFilePage:
    """In the order of the disc's own directories; `cursor` is the last id seen."""
    _disc(db, disc_id)
    stmt = select(DiscFile).where(DiscFile.disc_id == disc_id).order_by(DiscFile.id)
    if kind:
        stmt = stmt.where(DiscFile.kind == kind)
    if cursor:
        stmt = stmt.where(DiscFile.id > cursor)
    found = list(db.scalars(stmt.limit(limit + 1)))
    page = found[:limit]
    return DiscFilePage(
        items=[DiscFileOut.model_validate(f) for f in page],
        next_cursor=page[-1].id if len(found) > limit else None,
    )


@router.get("/{disc_id}/files/{file_id}")
def download_file(disc_id: str, file_id: str, db: Db) -> StreamingResponse:
    image, _ = _image(db, disc_id)
    f = db.get(DiscFile, file_id)
    if f is None or f.disc_id != disc_id:
        raise HTTPException(404, "file_not_found")
    name = entry_name(f.path).rpartition("/")[2]
    extents, bad, size = f.extents, f.bad, f.size

    def body() -> Iterator[bytes]:
        with image.open("rb") as img:
            yield from content(img, extents, bad, size)

    return StreamingResponse(
        body(),
        media_type="application/octet-stream",
        headers=_headers(name) | {"Content-Length": str(size)},
    )


@router.get("/{disc_id}/files.zip")
def download_zip(disc_id: str, db: Db, kind: Kind | None = None) -> StreamingResponse:
    image, name = _image(db, disc_id)
    # shortcut: the list (not the contents) is in memory, about 1 KB a file; a later index
    # replaces the rows, so page through them only with a snapshot
    stmt = select(
        DiscFile.path,
        DiscFile.size,
        DiscFile.mtime,
        DiscFile.extents,
        DiscFile.bad,
        DiscFile.damaged_bytes,
    ).where(DiscFile.disc_id == disc_id)
    if kind:
        stmt = stmt.where(DiscFile.kind == kind)
    files = list(db.execute(stmt.order_by(DiscFile.id)))
    return StreamingResponse(
        zip_stream(image, files), media_type="application/zip", headers=_headers(f"{name}.zip")
    )


@router.get("/{disc_id}/image")
def download_image(disc_id: str, db: Db) -> FileResponse:
    """The whole disc; zeros where nothing was read."""
    image, name = _image(db, disc_id)
    return FileResponse(
        image, media_type="application/octet-stream", headers=_headers(f"{name}.iso")
    )
