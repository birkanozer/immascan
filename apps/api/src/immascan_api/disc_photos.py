"""Photos of a read disc (m36): the import job and its routes.

A photo file is known by the sha256 of its bytes, so each is imported once however often it is on
the discs. Its place on this machine is made of ids and that hash; the name on the disc is only
kept as text.

The files come from strangers, so a child process decodes them (`originals.Decoder`). Should one
still take this process with it: before a file is opened its rows are committed as `trying`; a run
that finds such a mark knows what the run before it died of, drops that file (`crashed`) and goes
on.

A partly recovered photo is completed in place when a better copy of its file turns up: the same
file after another read of the disc, or one of the same name and size on another disc. That it is
the same file is seen from the bytes: equal wherever the damaged one has any. A photo that was ever
sent out keeps its bytes. How the files are exchanged: `_Import.swap` and `_tidy`."""

import contextlib
import errno
import hashlib
import logging
import mmap
import os
import shutil
import time
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import (
    ColumnElement,
    Engine,
    Select,
    String,
    and_,
    case,
    delete,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, aliased
from starlette.exceptions import HTTPException

from immascan_api import (
    analyse,
    decode,
    disc_files,
    disc_store,
    faces,
    geo,
    jobs,
    lowmem,
    originals,
    photo_meta,
    restore,
)
from immascan_api.albums import Name
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine, new_id, now
from immascan_api.disc_files import HASHABLE, TOO_LARGE_LOWMEM, UNHASHED
from immascan_api.discs import CHUNK_FREE, START_FREE, open_jobs
from immascan_api.jobs import JobError, JobLost
from immascan_api.models import (
    Album,
    Disc,
    DiscFile,
    Export,
    FaceSample,
    Job,
    JobStatus,
    KnownFile,
    Photo,
    PhotoFace,
    PhotoOriginal,
)

log = logging.getLogger(__name__)
FIRST_BATCH, MAX_BATCH = 10, 50  # files copied out and read by exiftool together
BATCH_BYTES = 256 << 20
WAIT_SECONDS = 2.0  # before it looks again whether the disc is indexed and checked
TRIES = 20  # photos of one name and size that a file is compared with
JPEG_SEGMENTS = 1000  # in the header of a file that is no trick
ROOM = 1.3  # originals plus previews, as a share of the originals
CHECKS = {"disc_index", "disc_hash"}  # jobs that say which photos there are
# an `import_error` that is none: the file is a damaged copy of a photo that is here
COPY = "copy"
DONE = ("added", "copies", "completed", "failed")  # what the import counts files as
# its bytes may still change: it never went anywhere, and no export is open or can be retried
REPLACEABLE = and_(
    Photo.status != "exported",
    Photo.exported_at.is_(None),
    ~exists().where(Export.photo_id == Photo.id),
)


# --- which files are new ---


def retried() -> tuple[str, ...]:
    """The `import_error`s that the next import clears."""
    return ("trying", "crashed", *(() if lowmem.active() else (TOO_LARGE_LOWMEM,)))


def standing(sha256: Any) -> ColumnElement[str]:
    """`known` (in ImmaScan or exported), `deleted` (by the user) or `new`."""
    why = select(KnownFile.why).where(KnownFile.sha256 == sha256).scalar_subquery()
    here = exists().where(PhotoOriginal.sha256 == sha256)
    return case((here | (why == "exported"), "known"), (why == "deleted", "deleted"), else_="new")


def hashes(*where: ColumnElement[bool]) -> Select[Any]:
    """One row per distinct photo hash. `state` is its standing, or `failed` when it is not known
    and could not be opened; a `crashed` one is still `new`, the next import tries it again."""
    lasting = case((DiscFile.import_error.in_(retried()), None), else_=DiscFile.import_error)
    h = (
        select(
            DiscFile.sha256,
            func.min(DiscFile.size).label("size"),
            (func.min(DiscFile.damaged_bytes) > 0).label("partly"),
            func.min(DiscFile.carved).label("carved"),
            func.max(lasting).label("error"),
        )
        .where(*HASHABLE, DiscFile.sha256.is_not(None), *where)
        .group_by(DiscFile.sha256)
        .subquery()
    )
    stands = standing(h.c.sha256)
    known = (stands == "known") | (h.c.error == COPY)
    state = case((h.c.error.is_(None), stands), (known, "known"), else_="failed")
    delivered = exists().where(KnownFile.sha256 == h.c.sha256)
    return select(h, state.label("state"), delivered.label("delivered"))


def wanted(with_deleted: bool) -> tuple[str, ...]:
    return ("new", "deleted") if with_deleted else ("new",)


def _begins(extents: disc_files.Spans) -> int | None:
    """Where on the disc a file is. Its path is not enough: behind it may be another file once the
    disc's last session can be read."""
    return next((at for at, _ in extents if at is not None), None)


def _kept(start: int, end: int, bad: disc_files.Spans) -> int:
    """Bytes of this range that are in no hole."""
    lost: int = sum(max(min(at + n, end) - max(at, start), 0) for at, n in bad)
    return end - start - lost


def _picture_data(path: Path) -> tuple[int, int] | None:
    """Where a JPEG's compressed picture begins and ends; None when its header is not whole."""
    with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as raw:
        at = 2
        for _ in range(JPEG_SEGMENTS):
            head = raw[at : at + 4]
            if len(head) < 4 or head[0] != 0xFF:
                return None
            next_ = at + 2 + int.from_bytes(head[2:], "big")
            if head[1] == 0xDA:
                end = raw.find(b"\xff\xd9", next_)
                return next_, end if end >= 0 else len(raw)
            at = next_
    return None


def _proves(whole: Path, size: int, bad: disc_files.Spans) -> bool:
    """That a damaged file with these holes and `whole`, a JPEG, are equal elsewhere means that
    they are the same picture: half of the file was recovered, and half of what is no header."""
    if (data := _picture_data(whole)) is None:
        return False
    return all(b > a and 2 * _kept(a, b, bad) >= b - a for a, b in ((0, size), data))


def _automatic(db: Session, photo_id: str) -> tuple[list[FaceSample], bool]:
    """The faces of the photo that were found and not touched since, and whether it has others."""
    rows = db.execute(
        select(PhotoFace, FaceSample).join(FaceSample).where(PhotoFace.photo_id == photo_id)
    ).all()
    auto = [
        s for f, s in rows
        if not (f.confirmed or f.rejected or s.person_id or s.stage != "unknown")
    ]  # fmt: skip
    return auto, len(auto) < len(rows)


def _laid_out(db: Session, photo: Photo) -> bool:
    """The user turned the photo, or marked places on it as it lies."""
    marked = photo.rejected_boxes or (photo.dust or {}).get("approved")
    return bool(photo.rotation or marked or _automatic(db, photo.id)[1])


def completable(disc_id: str) -> tuple[ColumnElement[bool], ...]:
    """New files of the disc under the path of a partly recovered photo from it."""
    partly = select(PhotoOriginal.path).join(Photo, Photo.id == PhotoOriginal.photo_id)
    return (
        DiscFile.disc_id == disc_id,
        *HASHABLE,
        DiscFile.sha256.is_not(None),
        DiscFile.import_error.is_(None),
        DiscFile.path.in_(
            partly.where(
                PhotoOriginal.disc_id == disc_id, PhotoOriginal.damaged_bytes > 0, REPLACEABLE
            )
        ),
        standing(DiscFile.sha256) == "new",
    )


# --- the import job ---


class _Over(Exception):
    """The disc was deleted, or another job imports it now: there is nothing left to do."""


class _Later(Exception):
    """The slice ends here; the file in hand is taken up again as it is then. With an argument:
    not before a pause."""


@dataclass
class _File:
    """A photo file to import. A copy of its row, which an index may replace at any time."""

    sha256: str
    path: str
    size: int
    mtime: str | None
    extents: disc_files.Spans
    bad: disc_files.Spans
    damaged_bytes: int
    carved: bool
    id: str = field(default_factory=new_id)  # of its photo
    error: str | None = None
    tags: originals.Tags = field(default_factory=originals.Tags)
    old: str | None = None  # the photo that is a more damaged copy of it
    old_sha256: str = ""
    crops: list[str] = field(default_factory=list)  # files to delete once the exchange is in
    swaps: bool = False  # `old` gets this file's bytes; else the new photo takes over its data


def _is_full(e: BaseException) -> bool:
    if isinstance(e, OperationalError):
        return "disk is full" in str(e)
    return isinstance(e, OSError) and e.errno in (errno.ENOSPC, errno.EDQUOT)


def _sync(path: Path) -> None:
    """A file's bytes, or a folder's names, are on the disk after this."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _set_error(db: Session, disc_id: str, error: str | None, *where: ColumnElement[bool]) -> None:
    """By hash, not by row: an index replaces the rows, and a photo can be listed twice."""
    db.execute(
        update(DiscFile).where(DiscFile.disc_id == disc_id, *where).values(import_error=error)
    )


def _settle(db: Session, disc_id: str, state: dict[str, Any]) -> bool:
    """What a run that died left: the one file it was decoding is `crashed`. Several marks mean
    that it died while preparing them, and any may be the cause: the next slice takes them one by
    one (`careful`). False when there was no mark. Changes `state`; the caller saves it."""
    trying = DiscFile.import_error == "trying"
    marked = select(func.count(DiscFile.sha256.distinct()))
    n = db.scalar(marked.where(DiscFile.disc_id == disc_id, trying)) or 0
    if n:
        _set_error(db, disc_id, "crashed" if n == 1 else None, trying)
        state["failed"] += n == 1
        state["careful"] = n > 1
    return n > 0


def _tidy(db: Session, data: Path, photo_id: str) -> None:
    """After an exchange of a photo's file, finished or cut off anywhere: its folder holds the
    files that the database names, and no others of that kind. Under the write lock, so that the
    import of another disc cannot commit an exchange whose files go here."""
    held = db.execute(update(Photo).where(Photo.id == photo_id).values(id=photo_id))
    if held.rowcount:  # type: ignore[attr-defined]
        _tidy_folder(db.get_one(Photo, photo_id), data)
    else:  # deleted meanwhile
        shutil.rmtree(data / "photos" / photo_id, ignore_errors=True)


def _tidy_folder(photo: Photo, data: Path) -> None:
    if photo.original is None or not (data / photo.master_path).is_file():
        return  # never take away what may be the last copy
    folder = data / "photos" / photo.id
    before = folder / f"preview-{photo.original.sha256[:12]}.jpg"
    if before.is_file():  # the exchange did not happen
        before.replace(folder / "preview.jpg")
    keep = {Path(p).name for p in (photo.master_path, photo.original.source_path) if p}
    for pattern in ("original-*", "source*", "preview-*"):
        for f in folder.glob(pattern):
            if f.name not in keep:
                f.unlink(missing_ok=True)


def _sweep(db: Session, data: Path, disc_id: str) -> None:
    """Empties the work folder of the disc's import, and clears up behind a run that died: a
    photo folder that was moved out of it and has no row, a half exchanged file."""
    work = disc_store.folder(data, disc_id) / "import"
    for moved in work.glob("*.moved"):
        if db.get(Photo, moved.stem) is None:
            shutil.rmtree(data / "photos" / moved.stem, ignore_errors=True)
    for swap in work.glob("*.swap"):
        _tidy(db, data, swap.stem)
    shutil.rmtree(work, ignore_errors=True)


def sweep_all(engine: Engine) -> None:
    """At start, while no job runs: what an import left that no job will take up again."""
    data = Settings.from_env().data
    with Session(engine) as db:
        for work in disc_store.folder(data, "x").parent.glob("*/import"):
            _sweep(db, data, work.parent.name)
            db.commit()


class _Import:
    """One slice of the import of a disc."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload, self.disc_id = payload, payload["disc_id"]
        self.data = Settings.from_env().data
        self.engine = make_engine(self.data / "immascan.db")
        self.work = disc_store.folder(self.data, self.disc_id) / "import"

    def state(self, db: Session) -> dict[str, Any]:
        """A copy of `discs.import_state`. The UPDATE takes the write lock first, so nobody (a
        Stop, another disc's import) changes anything between this and the commit."""
        row = db.execute(
            update(Disc)
            .where(Disc.id == self.disc_id)
            .values(label=Disc.label)
            .returning(Disc.import_state)
        ).first()
        if not jobs.owns(db, self.payload):
            raise JobLost("job_lost")
        job = self.payload.get("_job")
        if row is None or row[0] is None or (job and row[0]["job_id"] != job[0]):
            raise _Over
        return dict(row[0])

    def save(self, db: Session, state: dict[str, Any]) -> None:
        db.execute(update(Disc).where(Disc.id == self.disc_id).values(import_state=state))

    def finish(self, db: Session, state: dict[str, Any]) -> None:
        """The job is done in the commit that says so: a new import can start at once."""
        if state["added"] or state["completed"]:
            analyse.enqueue(db)
        jobs.complete(db, self.payload)

    def run(self) -> None:
        self.limit = time.monotonic() + jobs.SLICE_SECONDS
        self.handled, self.looked = 0, 0.0
        self.sweep()
        if (files := self.start()) is None:
            return
        pause = False
        self.decoder = originals.Decoder(self.work)
        try:
            self.take(files)
        except _Later as e:
            pause = bool(e.args)
        finally:
            self.decoder.stop()
        self.sweep()
        if self.end(self.handled if self.handled < len(files) else 2 * self.handled):
            if pause:
                time.sleep(WAIT_SECONDS)
            raise jobs.Again

    def take(self, files: list[_File]) -> None:
        # `careful`: each file is marked before anything reads it
        groups = [[f] for f in files] if self.careful else [files]
        for group in groups:
            if self.handled and time.monotonic() >= self.limit:
                return
            if not self.mark(group):
                return
            self.prepare(group)
            if len(group) > 1 and not self.mark(group[:1]):
                return
            for i, f in enumerate(group):
                photo = self.make(f) if f.error is None else None
                more = i + 1 < len(group) and time.monotonic() < self.limit
                going = jobs._retry(self.commit, f, photo, group[i + 1] if more else None)
                self.handled += 1
                if f.swaps and f.old:
                    with Session(self.engine) as db, db.begin():
                        _tidy(db, self.data, f.old)
                if not going:
                    return
                if not more:  # the next one is not marked: it must not be opened
                    break

    def sweep(self) -> None:
        with Session(self.engine) as db, db.begin():
            self.state(db)  # an old job of the disc must not take the files of the new one
            _sweep(db, self.data, self.disc_id)

    def start(self) -> list[_File] | None:
        """The files of this slice in the order of their paths; None when the import is over."""
        files: list[_File] = []
        with Session(self.engine) as db, db.begin():
            state = self.state(db)
            _settle(db, self.disc_id, state)
            if state["status"] == "failed":  # the user retried the job
                state |= {"status": "running", "error": None}
            waits = pause = bool(open_jobs(db, self.disc_id) & CHECKS)
            if state["status"] == "running" and not waits:
                # better bytes for a photo that is here: its album stands
                first = {} if state["complete"] else self.first(db)
                files, left = self.pick(db, state, first)
                if left and not files:
                    waits = True
                    pause = JobStatus.QUEUED not in first.values()  # else that one runs now
                elif not files:
                    state["status"] = "done"
            over = state["status"] != "running"
            if over:
                self.finish(db, state)
            self.save(db, state)
        if over:
            return None
        if waits:
            if pause:
                time.sleep(WAIT_SECONDS)
            raise jobs.Again
        self.careful: bool = state["careful"]
        self.done = sum(state[k] for k in DONE)
        self.total: int = state["total"]
        self.accept: bool = state["accept"]
        self.complete: bool = state["complete"]
        return files

    def first(self, db: Session) -> dict[str, str]:
        """The discs before this one that are being imported, and their jobs' status."""
        stmt = (
            select(Disc.id, Job.status)
            .join(Job, Job.id == Disc.import_state["job_id"].as_string())
            .where(
                Disc.id < self.disc_id,
                Disc.import_state["status"].as_string() == "running",
                ~Disc.import_state["complete"].as_boolean(),
                Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
            )
        )
        return {disc_id: status for disc_id, status in db.execute(stmt)}

    def pick(
        self, db: Session, state: dict[str, Any], first: Collection[str]
    ) -> tuple[list[_File], int]:
        """The next files, and how many there are. A photo on several discs goes to the first of
        them, with its album: it is left to an import of a disc in `first` for as long as that one
        still means to take it. The first disc waits for none, so the wait ends."""
        # of equal files the one that says most: a whole one, one with a name
        best = func.row_number().over(
            partition_by=DiscFile.sha256,
            order_by=(DiscFile.damaged_bytes, DiscFile.carved, DiscFile.path, DiscFile.id),
        )
        which: tuple[ColumnElement[bool], ...] = (
            DiscFile.disc_id == self.disc_id,
            *HASHABLE,
            DiscFile.sha256.is_not(None),
            DiscFile.import_error.is_(None),
            standing(DiscFile.sha256).in_(wanted(state["with_deleted"])),
        )
        order: tuple[Any, ...] = (DiscFile.path, DiscFile.id)
        if state["complete"]:  # some may turn out to be other files: `after` gets past them
            which = (*completable(self.disc_id), DiscFile.sha256 > state["after"])
            order = (DiscFile.sha256,)
        ranked = select(DiscFile.id, best.label("nth")).where(*which).subquery()
        theirs = aliased(DiscFile)
        taken = select(theirs.sha256).join(Disc, Disc.id == theirs.disc_id).where(
            Disc.id.in_(first),
            theirs.kind == "photo",
            theirs.sha256.is_not(None),
            func.coalesce(theirs.import_error, "trying") == "trying",
            or_(Disc.import_state["with_deleted"].as_boolean(), standing(theirs.sha256) == "new"),
        )  # fmt: skip
        left = db.execute(
            select(DiscFile.id, DiscFile.sha256.in_(taken))
            .join(ranked, ranked.c.id == DiscFile.id)
            .where(ranked.c.nth == 1)
            .order_by(*order)
        ).all()
        ids = [file_id for file_id, later in left if not later]
        state["total"] = sum(state[k] for k in DONE) + len(left)
        rows = db.scalars(
            select(DiscFile).where(DiscFile.id.in_(ids[: state["batch"]])).order_by(*order)
        )
        files: list[_File] = []
        size = 0
        for r in rows:
            size += r.size
            if files and size > BATCH_BYTES:
                break
            files.append(
                _File(
                    r.sha256 or "", r.path, r.size, r.mtime, r.extents, r.bad,
                    r.damaged_bytes, r.carved,
                )
            )  # fmt: skip
        self.newest = db.scalar(
            select(func.max(DiscFile.mtime)).where(DiscFile.disc_id == self.disc_id)
        )
        return files, len(left)

    def mark(self, files: list[_File]) -> bool:
        """`trying` for these files and no other; False when the user stopped the import."""
        with Session(self.engine) as db, db.begin():
            going = bool(self.state(db)["status"] == "running")
            _set_error(db, self.disc_id, None, DiscFile.import_error == "trying")
            if going:
                these = DiscFile.sha256.in_([f.sha256 for f in files])
                _set_error(db, self.disc_id, "trying", these)
        return going

    def room(self, size: int) -> None:
        if disc_store.free(self.data) < size + CHUNK_FREE:
            raise OSError(errno.ENOSPC, "low disk space")

    def prepare(self, files: list[_File]) -> None:
        """Copies the files into the work folder and reads their tags."""
        self.work.mkdir(exist_ok=True)  # no parents: it does not bring a deleted disc back
        with disc_store.image(self.data, self.disc_id).open("rb") as image:
            for f in files:
                self.room(f.size)
                try:
                    f.error = self.copy(image, f)
                except OSError as e:
                    if _is_full(e):
                        raise
                    f.error = self.failed(e)
        raw = {f.id: self.work / f"{f.id}.raw" for f in files if f.error is None}
        tags = originals.read_tags(list(raw.values()), self.between)
        for f in files:
            if f.id in raw:
                f.tags = tags[raw[f.id]]

    def copy(self, image: IO[bytes], f: _File) -> str | None:
        digest = hashlib.sha256()
        with (self.work / f"{f.id}.raw").open("xb") as out:
            for block in disc_files.content(image, f.extents, f.bad, f.size):
                self.pulse()
                digest.update(block)
                out.write(block)
            out.flush()
            os.fsync(out.fileno())
        # the image is not what it was when the file was hashed: this disk loses data
        return None if digest.hexdigest() == f.sha256 else "unreadable"

    def failed(self, e: Exception) -> str:
        """Not the file's fault for sure: the next import tries it again."""
        log.warning("disc %s: a photo failed: %s", self.disc_id, type(e).__name__)
        return "crashed"

    def report(self) -> None:
        if not jobs.report(self.payload, self.done / max(self.total, 1)):
            raise JobLost("job_lost")

    def between(self) -> None:
        """Also before the first file is in: the next slice then takes a single one."""
        self.looked = 0.0  # a call takes seconds: look for a Stop each time
        self.pulse()
        if time.monotonic() >= self.limit:
            raise _Later

    def pulse(self) -> None:
        """Between the blocks of a long file: ends the slice when the user stopped the import, or
        when its time is over and it did something already."""
        self.report()
        clock = time.monotonic()
        if self.handled and clock >= self.limit:
            raise _Later
        if clock - self.looked >= 1:
            self.looked = clock
            with Session(self.engine) as db:
                state = db.scalar(select(Disc.import_state).where(Disc.id == self.disc_id))
            if not state or state["status"] != "running":
                raise _Later

    def blocks(self, path: Path) -> Iterator[bytes]:
        with path.open("rb") as f:
            while block := f.read(disc_files.BLOCK):
                self.pulse()
                yield block

    def laid_over(self, better: Path, old: Path, size: int) -> Iterator[bytes]:
        """`better` in the length of the old file: cut, or filled up from the old one."""
        at = 0
        for path in (better, old):
            with path.open("rb") as f:
                f.seek(at)
                while block := f.read(min(disc_files.BLOCK, size - at)):
                    self.pulse()
                    at += len(block)
                    yield block

    def match(self, f: _File) -> None:
        """Is there a photo of the same file, with more or fewer holes? Sets `f.old` and `f.swaps`
        when this one is better, `f.error` to COPY when it is not. The same place on the same disc
        and equal bytes say so, or for a JPEG its name, size and enough equal bytes. In doubt it is
        another photo: a double does no harm, a lost picture does."""
        name = f.path.rpartition("/")[2]
        o = PhotoOriginal
        place = _begins(f.extents)
        same_place = and_(o.disc_id == self.disc_id, o.path == f.path, o.offset == place)
        same_name = and_(
            o.size == f.size, or_(o.path == name, o.path.endswith(f"/{name}", autoescape=True))
        )
        found = (
            select(o.photo_id, o.sha256, o.size, o.bad, o.damaged_bytes, o.format,
                   REPLACEABLE.label("free"), func.coalesce(same_place, False).label("here"),
                   func.coalesce(o.source_path, Photo.master_path).label("file"))
            .join(Photo, Photo.id == o.photo_id)
            .where(or_(
                and_(o.damaged_bytes > f.damaged_bytes, or_(same_place, same_name)),
                and_(o.damaged_bytes < f.damaged_bytes, same_name),
            ))
            .order_by(REPLACEABLE.desc(), same_place.desc(), o.photo_id)
            .limit(TRIES)
        )  # fmt: skip
        with Session(self.engine) as db:
            photos = db.execute(found).all()
        raw = self.work / f"{f.id}.raw"
        for p in photos:
            theirs = self.data / p.file
            if not theirs.is_file():
                continue
            if p.damaged_bytes < f.damaged_bytes:
                if (
                    p.format == "jpeg"
                    and _proves(theirs, f.size, f.bad)
                    and originals.completes(self.blocks(theirs), raw, f.bad)
                ):
                    f.error = COPY
                    return
                continue
            # A carved file whose end was lost ran on until something else began, so its better copy
            # may be shorter. Any other file that got shorter would take recovered bytes away.
            if f.size < p.size and not (f.carved and not f.damaged_bytes):
                continue
            if not (p.here or (p.format == "jpeg" and _proves(raw, p.size, p.bad))):
                continue
            if originals.completes(self.laid_over(raw, theirs, p.size), theirs, p.bad):
                f.old, f.old_sha256, f.swaps = p.photo_id, p.sha256, p.free
                return

    def make(self, f: _File) -> Photo | None:
        """The photo's folder at its final place and its row, not added yet. None when there is
        nothing to add; `f.error` says why, when it is the file."""
        self.report()
        self.room(0)
        try:
            self.match(f)
            if f.error or (self.complete and not f.swaps):
                return None
            photo = self.build(f)
            return photo if f.swaps or not self.complete else None  # `_sweep` takes the folder
        except _Later, JobError:
            raise
        except decode.Unusable as e:
            f.error = str(e)
            if f.error == "too_large" and lowmem.active():
                f.error = TOO_LARGE_LOWMEM
        except Exception as e:
            if _is_full(e):
                raise
            f.error = self.failed(e)
        return None

    def build(self, f: _File) -> Photo:
        raw, folder = self.work / f"{f.id}.raw", self.work / f.id
        folder.mkdir()
        stem = f"original-{f.sha256[:12]}"
        master, preview = folder / f"{stem}.png", folder / "preview.jpg"
        shot = self.decoder.picture(raw, master, preview, self.pulse)
        fmt, source = shot.format, None
        if fmt in ("bmp", "gif"):
            source = folder / f"source-{f.sha256[:12]}.{fmt}"
            raw.rename(source)
            fmt = "png"
            _sync(master)
        else:
            suffix = next(s for s, name in decode.FORMATS.items() if name == fmt)
            master = folder / f"{stem}{suffix}"
            raw.rename(master)
        _sync(preview)
        _sync(folder)
        photo, original = self.photo(f, shot)
        if f.swaps:
            with Session(self.engine) as db:
                old = db.get(Photo, f.old)
                if old and old.original and old.original.orientation != original.orientation:
                    f.swaps = not _laid_out(db, old)  # else a photo of its own
        home = f"photos/{f.old if f.swaps else f.id}"
        photo.master_path, original.format = f"{home}/{master.name}", fmt
        if source:
            original.source_path = f"{home}/{source.name}"
        if f.swaps:
            self.lay_beside(f, folder, self.data / home)
            return photo
        (self.work / f"{f.id}.moved").touch()  # see `_sweep`
        _sync(self.work)
        photos = self.data / "photos"
        photos.mkdir(exist_ok=True)
        folder.rename(photos / f.id)
        _sync(photos)
        return photo

    def lay_beside(self, f: _File, folder: Path, home: Path) -> None:
        """Before an exchange: the new files next to the old ones, which stay as they are, and the
        old preview under the name of its file. `_tidy` undoes it while the row is the old one."""
        if f.sha256[:12] == f.old_sha256[:12]:  # made to collide: it would overwrite the old file
            raise decode.Unusable("unreadable")
        (self.work / f"{f.old}.swap").touch()
        _sync(self.work)
        kept = self.work / "kept.jpg"
        shutil.copyfile(home / "preview.jpg", kept)
        _sync(kept)
        kept.rename(home / f"preview-{f.old_sha256[:12]}.jpg")  # all of it or nothing
        for new in folder.iterdir():
            name = f"preview-{f.sha256[:12]}.jpg" if new.name == "preview.jpg" else new.name
            new.rename(home / name)
        _sync(home)

    def swap(self, db: Session, f: _File, new: Photo) -> None:
        """The exchange, inside the transaction that says so: the old photo with the new file.
        What the user did with it stays. `_Later` when it may not be changed (any more)."""
        photo = db.get(Photo, f.old)
        if photo is None or photo.original is None or new.original is None:
            raise _Later
        o, n = photo.original, new.original
        free = db.scalar(select(REPLACEABLE).where(Photo.id == photo.id))
        if o.sha256 != f.old_sha256 or not free:  # an export began: the next slice sees it
            raise _Later
        home = self.data / "photos" / photo.id
        preview = home / f"preview-{f.sha256[:12]}.jpg"
        ours = [self.data / p for p in (new.master_path, n.source_path) if p]
        if not all(p.is_file() for p in (preview, *ours)):  # another disc's import tidied up
            raise _Later
        reads = Job.payload["photo_id"].as_string() == photo.id
        if analyse.phase(o.analysed) == analyse.WORKING:
            reads |= Job.kind == analyse.KIND
        if db.scalar(select(Job.id).where(Job.status == JobStatus.RUNNING, reads).limit(1)):
            raise _Later("pause")  # it would take the vanished file for a bad photo
        if o.orientation != n.orientation:
            if _laid_out(db, photo):  # since `build` looked
                raise _Later
            photo.orientation_unsure = False  # it was about the photo as it lay
        found, touched = _automatic(db, photo.id)
        for sample in [] if touched else found:  # cut from the damaged picture
            f.crops.append(sample.crop_path)
            db.delete(sample)  # and its box
        if o.disc_id == self.disc_id and o.path == f.path:
            o.offset = n.offset
        for name in ("sha256", "size", "format", "source_path", "width", "height", "orientation",
                     "bad", "damaged_bytes"):  # fmt: skip
            setattr(o, name, getattr(n, name))
        if (n.taken_at and not o.taken_at) or (n.lat is not None and o.lat is None):
            for name in ("taken_at", "doubtful", "camera", "lat", "lon"):
                setattr(o, name, getattr(n, name))
            o.hint_open = True  # its tags were in a hole: offered now, not applied
        # faces too, but a search would double a box that the user moved
        o.analysed = analyse.WAITING | (analyse.SEARCHED if touched else 0)
        photo.master_path, photo.rect = new.master_path, new.rect
        # as for a new photo: not `deleted` any more, or it would count as done with
        db.execute(delete(KnownFile).where(KnownFile.sha256 == f.sha256))
        # the damaged copy, wherever it is listed, is no new photo now
        db.execute(
            update(DiscFile).where(DiscFile.sha256 == f.old_sha256).values(import_error=COPY)
        )
        if photo.colour is not None and not restore.untouched(photo):  # else `photo_analyse`
            restore.enqueue_render(db, photo)
        dust = photo.dust or {}
        if dust.get("mask") and not dust.get("approved"):  # else the user has seen or edited it
            restore.enqueue_dust(db, photo)
        db.flush()
        preview.replace(home / "preview.jpg")

    def take_over(self, photo: Photo, old: Photo) -> None:
        """The better copy of a photo that was sent out is a photo of its own, with what the user
        said about the first."""
        photo.album_id, photo.description = old.album_id, old.description
        if (was := old.original) and (new := photo.original):
            new.date_settled, new.place_settled = was.date_settled, was.place_settled
            if was.date_settled:  # also when it was removed
                photo_meta.set_date(photo, photo_meta.NO_DATE)
            if was.place_settled:
                photo_meta.set_place(photo, None)
        if old.date_kind != "none":
            for name in ("date_kind", "date_from", "date_to", "date_text", "date_from_album"):
                setattr(photo, name, getattr(old, name))
            if photo.original and not old.date_from_album:  # nothing doubtful is left
                photo.original.hint_open = False
                photo.status = "ready" if self.accept else photo.status
        if old.place_name is not None:
            for name in ("place_name", "lat", "lon", "place_id", "place_from_album"):
                setattr(photo, name, getattr(old, name))

    def photo(self, f: _File, shot: originals.Picture) -> tuple[Photo, PhotoOriginal]:
        t, w, h = f.tags, shot.width, shot.height
        doubt = t.taken_at is not None and originals.doubtful(t.taken_at, self.newest, now())
        file_date = f.mtime[:10] if f.mtime else None
        offers = bool(t.taken_at or file_date) or t.lat is not None
        original = PhotoOriginal(
            disc_id=self.disc_id, path=f.path, offset=_begins(f.extents), sha256=f.sha256,
            size=f.size, width=w, height=h, orientation=shot.orientation,
            taken_at=t.taken_at, file_date=file_date, camera=t.camera, lat=t.lat, lon=t.lon,
            doubtful=doubt, hint_open=doubt if self.accept else offers,
            carved=f.carved, bad=f.bad, damaged_bytes=f.damaged_bytes,
        )  # fmt: skip
        if shot.orientation > 4:
            w, h = h, w  # as it is shown
        photo = Photo(
            id=f.id,
            rect={"cx": w / 2, "cy": h / 2, "w": float(w), "h": float(h), "angle": 0.0},
            status="ready" if self.accept and not doubt else "review",
            original=original,
        )
        if self.accept and t.taken_at and not doubt:
            day = t.taken_at[:10]
            photo.date_kind, photo.date_from, photo.date_to = "exact", day, day
        if self.accept and t.lat is not None and t.lon is not None:
            with Session(self.engine) as db:
                near = geo.nearest_local(db, t.lat, t.lon)
            photo.place_name = near.name[:200] if near else f"{t.lat:.5f}, {t.lon:.5f}"
            photo.lat, photo.lon = t.lat, t.lon
        return photo, original

    def commit(self, f: _File, photo: Photo | None, next_: _File | None) -> bool:
        """Everything about one file at once: its photo or its error, the counts, and the mark on
        the next one. False when the user stopped the import."""
        f.crops.clear()
        with Session(self.engine) as db, db.begin():
            state = self.state(db)
            if f.error == COPY:
                state["copies"] += 1
            elif f.error:
                state["failed"] += 1
            elif photo is None:
                pass  # `complete`: another file under that path
            elif db.scalar(select(standing(f.sha256))) not in wanted(state["with_deleted"]):
                state["copies"] += 1  # another disc brought it meanwhile; `_sweep` clears up
            elif f.swaps:
                self.swap(db, f, photo)
                state["completed"] += 1
            else:
                photo.album_id = state["album_id"]
                if old := db.get(Photo, f.old) if f.old else None:
                    self.take_over(photo, old)
                album = db.get(Album, photo.album_id) if photo.album_id else None
                photo.album_id = album.id if album else None  # deleted meanwhile: Default
                photo_meta.album_fill(photo, album)
                # left unset, the render decides, as for a scan
                if album is None or not (album.presets or {}).get("disc_colour"):
                    photo.colour = {"enabled": False}
                photo.index = state["seq"]
                state["seq"] += 1
                state["added"] += 1
                state["held"] += self.accept and photo.status == "review"
                db.add(photo)
                # deleted once and wanted again: from now on its export says when it is done with
                db.execute(delete(KnownFile).where(KnownFile.sha256 == f.sha256))
            _set_error(db, self.disc_id, f.error, DiscFile.sha256 == f.sha256)
            going = bool(state["status"] == "running")
            if going and next_:
                _set_error(db, self.disc_id, "trying", DiscFile.sha256 == next_.sha256)
            state["after"] = f.sha256
            self.save(db, state)
        faces.unlink_crops(self.data, f.crops)
        self.done += 1
        return going

    def end(self, batch: int) -> bool:
        """After a slice; False when the user stopped the import. The next slice copies out what
        this one had time for."""
        with Session(self.engine) as db, db.begin():
            state = self.state(db)
            state |= {"careful": False, "batch": min(max(batch, 1), MAX_BATCH)}
            _set_error(db, self.disc_id, None, DiscFile.import_error == "trying")
            if not (going := bool(state["status"] == "running")):
                self.finish(db, state)
            self.save(db, state)
        return going

    def give_up(self) -> None:
        """After an error that is no crash: no file is to blame."""
        with Session(self.engine) as db, db.begin():
            self.state(db)
            _set_error(db, self.disc_id, None, DiscFile.import_error == "trying")
        self.sweep()


def import_job(payload: dict[str, Any]) -> None:
    """Job handler: the new photos of the disc, a slice at a time."""
    work = _Import(payload)
    try:
        try:
            work.run()
        except jobs.Again, JobLost, _Over:
            raise
        except Exception as e:
            try:
                work.give_up()
            except OSError, OperationalError:  # the disk is full: `import_failed` settles it
                log.warning("disc %s: import not cleaned up", work.disc_id)
            if _is_full(e):
                raise JobError("disk_full") from e
            raise
    except _Over:
        return
    finally:
        work.engine.dispose()


def import_failed(db: Session, payload: dict[str, Any]) -> None:
    """A job that died of a file goes on without it, as a new job. It ends: each round takes at
    least one file off the list."""
    disc = db.get(Disc, payload["disc_id"])
    if disc is None or disc.import_state is None:
        return
    state = dict(disc.import_state)
    job = db.get(Job, state["job_id"])
    if job is None or job.status != JobStatus.FAILED:  # an older job of the disc
        return
    with contextlib.suppress(OSError):  # else the next import does it
        _sweep(db, Settings.from_env().data, disc.id)
    crashed = _settle(db, disc.id, state)
    if crashed and state["status"] == "running":
        job = Job(kind="disc_import", payload={"disc_id": disc.id})
        db.add(job)
        db.flush()
        state["job_id"] = job.id
    else:
        if state["status"] == "running":
            code = job.error or ""
            state |= {"status": "failed", "error": code if code.isidentifier() else "import_failed"}
        if state["added"] or state["completed"]:
            analyse.enqueue(db)
    disc.import_state = state


def hash_job(payload: dict[str, Any]) -> None:
    """Job handler: `disc_files.hash_job`, and then an import of only the better copies of photos
    that are here: nobody has to ask for those."""
    disc_files.hash_job(payload)
    disc_id = payload["disc_id"]
    engine = make_engine(Settings.from_env().data / "immascan.db")
    try:
        with Session(engine) as db, db.begin():
            if not jobs.complete(db, payload):  # first: it takes the write lock
                raise JobLost("job_lost")
            disc = db.get(Disc, disc_id)
            if disc is None or disc.import_state is None:
                return
            if disc.want or open_jobs(db, disc_id):  # they bring another hash job, or do it
                return
            better = select(DiscFile.id).where(*completable(disc_id)).limit(1)
            if db.scalar(better) is not None:
                keep = {k: disc.import_state[k] for k in ("accept", "album_id")}
                _queue(db, disc, **keep, complete=True)
    finally:
        engine.dispose()


def _queue(db: Session, disc: Disc, **options: Any) -> None:
    job = Job(kind="disc_import", payload={"disc_id": disc.id})
    db.add(job)
    db.flush()
    disc.import_state = {
        "job_id": job.id, "status": "running", "album_id": None, "total": 0, "added": 0,
        "copies": 0, "completed": 0, "held": 0, "failed": 0, "error": None,
        # the job's own: `seq` numbers the photos of a disc over all its imports
        "with_deleted": False, "seq": (disc.import_state or {}).get("seq", 0),
        "batch": FIRST_BATCH, "careful": False, "complete": False, "after": "",
    } | options  # fmt: skip


jobs.HANDLERS["disc_hash"] = hash_job
jobs.HANDLERS["disc_import"] = import_job
jobs.ON_FAIL["disc_import"] = import_failed


# --- routes ---

# included before discs.router: /discs/photos is no disc id
router = APIRouter(prefix="/api/discs", tags=["discs"], dependencies=[Depends(require_session)])


class ImportOut(BaseModel):
    job_id: str
    status: Literal["running", "done", "stopped", "failed"]
    accept: bool
    album_id: str
    total: int
    added: int
    copies: int  # brought by another disc meanwhile, or damaged copies of photos that are here
    completed: int  # partly recovered photos that got better bytes
    held: int  # accepted, but in Review: the camera's date looks wrong
    sideways: int
    failed: int
    error: str | None


class DiscPhotosOut(BaseModel):
    """`new`, `known`, `deleted` and `failed` share out the distinct photos. One whose import
    crashed is `new` again, and in `import.failed`."""

    checking: bool  # may be true during an import, which then waits for it
    checked: int
    total: int
    new: int
    new_bytes: int
    known: int
    deleted: int
    lost: int
    failed: int
    new_partly: int
    new_carved: int  # whole ones only: with `new_partly` and the rest they add up to `new`
    finished: bool
    import_: ImportOut | None = Field(serialization_alias="import")


def summary(db: Session, disc: Disc) -> DiscPhotosOut:
    def count(*where: ColumnElement[bool]) -> Any:
        return func.count().filter(*where)

    photo = DiscFile.kind == "photo"
    files = db.execute(
        select(
            count(*HASHABLE).label("total"),
            count(*HASHABLE, *UNHASHED).label("unhashed"),
            count(
                *HASHABLE, DiscFile.sha256.is_(None), DiscFile.import_error.is_not(None)
            ).label("failed"),
            count(photo, DiscFile.damaged_bytes > 0).label("damaged"),
            count(photo, DiscFile.size > 0, DiscFile.size <= DiscFile.damaged_bytes).label("lost"),
            count(DiscFile.kind == "video").label("videos"),
        ).where(DiscFile.disc_id == disc.id)
    ).one()  # fmt: skip
    h = hashes(DiscFile.disc_id == disc.id).subquery()
    groups = {
        r.state: r
        for r in db.execute(
            select(
                h.c.state,
                func.count().label("n"),
                func.sum(h.c.size).label("bytes"),
                count(h.c.partly).label("partly"),
                count(h.c.carved, ~h.c.partly).label("carved"),
                count(h.c.delivered).label("delivered"),
            ).group_by(h.c.state)
        )
    }
    n = {k: groups[k].n if k in groups else 0 for k in ("new", "known", "deleted", "failed")}
    new = groups.get("new")
    opened = [g for state, g in groups.items() if state != "failed"]
    running = open_jobs(db, disc.id)
    out = None
    if state := disc.import_state:
        sideways = select(func.count()).select_from(Photo).join(PhotoOriginal)
        sideways = sideways.where(
            PhotoOriginal.disc_id == disc.id,
            Photo.orientation_unsure,
            Photo.status.in_(("review", "ready")),
        )
        album = state["album_id"] or photo_meta.DEFAULT_ALBUM
        out = ImportOut.model_validate(
            state | {"album_id": album, "sideways": db.scalar(sideways) or 0}
        )
    return DiscPhotosOut(
        checking=bool(running & CHECKS),
        checked=files.total - files.unhashed,
        total=files.total,
        new=n["new"],
        new_bytes=new.bytes if new else 0,
        known=n["known"],
        deleted=n["deleted"],
        lost=files.lost,
        failed=n["failed"] + files.failed,
        new_partly=new.partly if new else 0,
        new_carved=new.carved if new else 0,
        # the user is told to delete the disc: not while a photo may still be on it, seen or not
        finished=bool(opened)
        and all(g.delivered == g.n for g in opened)
        and not (files.unhashed or files.damaged or files.videos or running)
        and not (disc.want or disc.warnings),
        import_=out,
    )


def _disc(db: Session, disc_id: str) -> Disc:
    """As it is now: call it inside the disc's lock before a change."""
    db.rollback()
    if (disc := db.get(Disc, disc_id)) is None:
        raise HTTPException(404, "disc_not_found")
    return disc


class ListedDisc(BaseModel):
    id: str
    new: int
    finished: bool
    image_bytes: int


class DiscsPhotosOut(BaseModel):
    discs: list[ListedDisc]
    new: int  # each photo once, however many discs have it


@router.get("/photos")
def list_photos(db: Db) -> DiscsPhotosOut:
    data, listed = Settings.from_env().data, []
    for disc in db.scalars(select(Disc).order_by(Disc.id)).all():
        s = summary(db, disc)
        size = disc_store.image_bytes(data, disc.id)
        listed.append(ListedDisc(id=disc.id, new=s.new, finished=s.finished, image_bytes=size))
    h = hashes().subquery()
    new = db.scalar(select(func.count()).select_from(h).where(h.c.state == "new")) or 0
    return DiscsPhotosOut(discs=listed, new=new)


class ImportIn(BaseModel):
    """Neither album: the Default one."""

    model_config = ConfigDict(extra="forbid")
    accept: bool
    album_id: str | None = None
    new_album: Name | None = None  # an album of that name is used if there is one
    with_deleted: bool = False

    @model_validator(mode="after")
    def _one_album(self) -> ImportIn:
        if self.album_id is not None and self.new_album is not None:
            raise ValueError("two albums")
        return self


def _start(db: Session, disc_id: str, body: ImportIn) -> None:
    with disc_store.lock(disc_id):
        disc = _disc(db, disc_id)
        running = open_jobs(db, disc_id)
        if "disc_import" in running:
            raise HTTPException(409, "disc_importing")
        if disc.want or running:
            raise HTTPException(409, "disc_busy")
        here = DiscFile.disc_id == disc_id
        unhashed, size = db.execute(
            select(func.count(), func.coalesce(func.sum(DiscFile.size), 0)).where(
                here, *HASHABLE, *UNHASHED
            )
        ).one()

        def new(where: ColumnElement[bool]) -> tuple[int, int]:
            h = hashes(where).subquery()
            stmt = select(func.count(), func.coalesce(func.sum(h.c.size), 0))
            row = db.execute(stmt.where(h.c.state.in_(wanted(body.with_deleted)))).one()
            return row[0], row[1]

        total = new(here)[0] + unhashed
        if not total:
            raise HTTPException(409, "nothing_to_import")
        # what the imports that are under way still need counts too
        others = select(Job.payload["disc_id"].as_string()).where(
            Job.kind == "disc_import", Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING))
        )
        size += new(here | DiscFile.disc_id.in_(others))[1]
        if disc_store.free(Settings.from_env().data) < ROOM * size + START_FREE:
            raise HTTPException(507, "disk_full")
        # from here on it holds the write lock: nothing slow
        # a restart in the middle of a decode looks like a crash: such a file gets another try
        _set_error(db, disc_id, None, DiscFile.import_error.in_(retried()))
        if unhashed:  # left by a cancelled or failed check; the import waits for the new one
            disc_files.queue_hash(db, disc_id)
        album_id = photo_meta.album_ref(db, body.album_id)
        if body.new_album is not None:
            named = select(Album).where(Album.name == body.new_album).order_by(Album.id).limit(1)
            if (album := db.scalar(named)) is None:
                album = Album(name=body.new_album)
                db.add(album)
                db.flush()
            album_id = album.id
        _queue(
            db, disc, accept=body.accept, album_id=album_id, total=total,
            with_deleted=body.with_deleted,
        )  # fmt: skip
        db.commit()


class AllIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accept: bool


class Skipped(BaseModel):
    id: str
    code: str


class StartedOut(BaseModel):
    started: list[str]
    skipped: list[Skipped]  # every other disc, the ones with nothing to import too


@router.post("/photos", status_code=202)
def import_all(body: AllIn, db: Db) -> StartedOut:
    """The new photos of every disc, each disc into an album of its name."""
    out = StartedOut(started=[], skipped=[])
    stmt = select(Disc.id, Disc.label, func.coalesce(Disc.last_read_at, Disc.created_at))
    for disc_id, label, date in db.execute(stmt.order_by(Disc.id)).all():
        name = (label or "").strip()[:80].strip() or f"Disc {date[:10]}"
        try:
            _start(db, disc_id, ImportIn(accept=body.accept, new_album=name))
            out.started.append(disc_id)
        except HTTPException as e:
            db.rollback()
            out.skipped.append(Skipped(id=disc_id, code=e.detail))
    return out


@router.get("/{disc_id}/photos")
def get_photos(disc_id: str, db: Db) -> DiscPhotosOut:
    return summary(db, _disc(db, disc_id))


@router.post("/{disc_id}/photos", status_code=202)
def import_photos(disc_id: str, body: ImportIn, db: Db) -> DiscPhotosOut:
    """Import what is new. Files that were never hashed (their check was cancelled or failed) are
    checked first, and imported in the same go."""
    _start(db, disc_id, body)
    return summary(db, _disc(db, disc_id))


@router.post("/{disc_id}/photos/stop")
def stop_import(disc_id: str, db: Db) -> DiscPhotosOut:
    """Photos that are in stay. The job ends after the file in its hands; one that waits for its
    turn ends here."""
    with disc_store.lock(disc_id):
        _disc(db, disc_id)
        if "disc_import" in open_jobs(db, disc_id):
            # one statement: the job writes this column too
            stopped = func.json_set(Disc.import_state, "$.status", "stopped", type_=String)
            state = db.scalar(
                update(Disc)
                .where(Disc.id == disc_id)
                .values(import_state=stopped)
                .returning(Disc.import_state)
            )
            waited = db.scalar(
                update(Job)
                .where(Job.id == (state or {}).get("job_id"), Job.status == JobStatus.QUEUED)
                .values(status=JobStatus.DONE, finished_at=now())
                .returning(Job.id)
            )
            if waited and state and (state["added"] or state["completed"]):
                analyse.enqueue(db)
            db.commit()
            if waited:
                _sweep(db, Settings.from_env().data, disc_id)
                db.commit()
        return summary(db, _disc(db, disc_id))
