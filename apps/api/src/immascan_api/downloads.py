"""Photos downloaded in the browser (m42): the `photo_download` job writes the files into
`data/downloads/<job id>/`, the file route sends one as it is and more as a ZIP made on the fly.

A download is no export: the server cannot know that the browser saved the file, and cleanup
deletes exported photos. Nothing here touches a photo's status, `exports` or the hash tables."""

import contextlib
import logging
import os
import shutil
import time
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import ObjectDeletedError, StaleDataError
from starlette.exceptions import HTTPException

from immascan_api import auth, disc_store, exiftool, jobs, lowmem, metadata
from immascan_api.cleanup import setting
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine, new_id
from immascan_api.disc_files import BLOCK, Names, _entry, _headers, _Pipe
from immascan_api.discs import CHUNK_FREE
from immascan_api.exports import (
    DEFAULT_QUALITY,
    DEFAULT_TEMPLATE,
    SLICE_SECONDS,
    Options,
    decide_colour,
    filename,
    formats_of,
    master_file,
    picture_file,
)
from immascan_api.models import Job, JobStatus, Photo

log = logging.getLogger(__name__)
KIND = "photo_download"
MAX_PHOTOS = 50
KEEP_SECONDS = 6 * 3600


def _folder(data: Path, job_id: str) -> Path:
    return data / "downloads" / job_id


def sweep(db: Session, data: Path) -> None:
    """Remove the download folders older than `KEEP_SECONDS`, with or without a job; never those
    of a job that is still to run."""
    if not (root := data / "downloads").is_dir():
        return
    open_ = Job.status.in_([JobStatus.QUEUED, JobStatus.RUNNING])
    busy = set(db.scalars(select(Job.id).where(Job.kind == KIND, open_)))
    for folder in root.iterdir():
        with contextlib.suppress(OSError):  # gone meanwhile
            if folder.name not in busy and folder.lstat().st_mtime < time.time() - KEEP_SECONDS:
                shutil.rmtree(folder, ignore_errors=True)


def sweep_all() -> None:
    """`sweep` for `cleanup.daily`: at start and then hourly."""
    data = Settings.from_env().data
    engine = make_engine(data / "immascan.db")
    try:
        with Session(engine) as db:
            sweep(db, data)
    finally:
        engine.dispose()


# --- worker --------------------------------------------------------------------------------


def _render(
    db: Session,
    data: Path,
    photo_id: str,
    options: dict[str, Any],
    fmt: str,
    tmp: Path,
    names: Names,
) -> list[Path]:
    """Make the file of one photo (and its master) under `tmp`, synced and with their names."""
    out_dir = tmp / "out"  # apart from the names the export functions use in `tmp`
    out_dir.mkdir()
    with lowmem.room():
        if (photo := db.get(Photo, photo_id)) is None:
            raise LookupError("photo_gone")
        decide_colour(db, data, photo)
        base = filename(setting(db, "filename_template", DEFAULT_TEMPLATE), photo)
        quality = setting(db, "jpeg_quality", DEFAULT_QUALITY)
        # shortcut: no counterpart of the export's `_goes_again`: a photo edited while its file
        # is made comes with the old values; compare `_content` here if that ever bites
        out, faces, untouched = picture_file(db, data, photo, options, fmt, quality, tmp)
        made = [out.replace(out_dir / names.unique(f"{base}{out.suffix}"))]
        if options.get("include_master") and not untouched:
            strip = bool(options.get("strip_faces"))
            master = master_file(data, photo, tmp, faces, strip)
            name = names.unique(f"{made[0].stem}-master{master.suffix}")
            made.append(master.replace(out_dir / name))
    for path in made:
        disc_store.sync(path)  # else a power cut may leave the name with no bytes
    return made


def run_download(payload: dict[str, Any]) -> None:
    """Job handler. Whatever goes wrong becomes a code: `jobs.error` takes no exception text."""
    try:
        _run(payload)
    except jobs.Again, jobs.JobError:
        raise
    except Exception as ex:
        log.warning("download job %s failed: %s", payload["id"], type(ex).__name__)
        code = "disk_full" if disc_store.is_full(ex) else "download_failed"
        raise jobs.JobError(code) from None


def _own(db: Session, payload: dict[str, Any]) -> None:
    """A run that was taken for dead stops: the new one writes into the same folder."""
    if not jobs.owns(db, payload):
        db.rollback()
        raise jobs.JobLost("job_lost")


def _run(payload: dict[str, Any]) -> None:
    """One photo after another, `SLICE_SECONDS` of them at a time. A photo that
    fails is recorded as a code and left out."""
    data = Settings.from_env().data
    folder = _folder(data, payload["id"])
    folder.mkdir(parents=True, exist_ok=True)
    ids, options = payload["photo_ids"], payload["options"]
    names = Names()
    for name in payload["files"]:
        names.unique(name)
    start, end = payload["next"], time.monotonic() + SLICE_SECONDS
    engine = make_engine(data / "immascan.db")
    try:
        with Session(engine) as db, exiftool.keep():
            for i in range(start, len(ids)):
                if i > start and time.monotonic() >= end:  # one at least
                    raise jobs.Again
                _own(db, payload)
                db.commit()  # `owns` takes the write lock: not to be held while rendering
                if disc_store.free(data) < CHUNK_FREE:
                    raise jobs.JobError("disk_full")
                # in the folder: the renames stay on one volume. Its own name: a run that was
                # taken for dead may still be at work next to this one
                with TemporaryDirectory(
                    dir=folder, prefix=".tmp-", ignore_cleanup_errors=True
                ) as tmp:
                    made: list[Path] = []
                    failed = payload["failed"]
                    try:
                        fmt = payload["formats"][ids[i]]
                        made = _render(db, data, ids[i], options, fmt, Path(tmp), names)
                    except Exception as ex:
                        db.rollback()
                        # asked before the clean-up gives the space back; libvips has no errno
                        if disc_store.is_full(ex) or disc_store.free(data) < CHUNK_FREE:
                            raise jobs.JobError("disk_full") from None
                        if isinstance(ex, ObjectDeletedError | StaleDataError) or (
                            db.get(Photo, ids[i]) is None
                        ):
                            code = "photo_gone"
                        elif isinstance(ex, metadata.MetadataError):
                            code = "metadata_failed"
                        else:
                            code = "render_failed"
                        log.warning("download of photo %s failed: %s", ids[i], code)
                        failed = [*failed, {"photo_id": ids[i], "error": code}]
                    _own(
                        db, payload
                    )  # holds the write lock: nobody takes the job before the commit
                    for path in made:
                        path.replace(folder / path.name)
                    disc_store.sync(folder)
                    files = [*payload["files"], *(path.name for path in made)]
                    jobs.remember(db, payload, next=i + 1, files=files, failed=failed)
                    db.commit()
                jobs.report(payload, (i + 1) / len(ids))
    finally:
        engine.dispose()
    if not payload["files"]:
        raise jobs.JobError("download_failed")


def _remove(db: Session, payload: dict[str, Any]) -> None:
    shutil.rmtree(_folder(Settings.from_env().data, payload["id"]), ignore_errors=True)


def _retry(db: Session, payload: dict[str, Any]) -> None:
    """A retry starts from nothing."""
    _remove(db, payload)
    fresh = payload | {"next": 0, "files": [], "failed": []}
    db.execute(update(Job).where(Job.id == payload["id"]).values(payload=fresh))


jobs.HANDLERS[KIND] = run_download
jobs.ON_FAIL[KIND] = _remove
jobs.ON_RETRY[KIND] = _retry


# --- API -----------------------------------------------------------------------------------

router = APIRouter(
    prefix="/api/downloads", tags=["downloads"], dependencies=[Depends(auth.require_session)]
)


class DownloadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    photo_ids: list[str] = Field(min_length=1, max_length=MAX_PHOTOS)
    options: Options = Options()

    @field_validator("photo_ids")
    @classmethod
    def unique(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("duplicate_id")
        return v


class DownloadFailed(BaseModel):
    photo_id: str
    error: str


class DownloadOut(BaseModel):
    status: JobStatus
    error: str | None
    progress: float
    ready: bool  # done, and the files are still there
    count: int | None  # these three: null while not ready
    size: int | None  # of the files together
    name: str | None  # of what `/file` gives
    failed: list[DownloadFailed]


@router.post("", status_code=202)
def create_download(body: DownloadIn, db: Db) -> dict[str, str]:
    sweep(db, Settings.from_env().data)
    formats = formats_of(db, body.photo_ids, body.options.format)
    if None in formats.values():
        raise HTTPException(422, "video_not_downloadable")
    job_id = new_id()
    payload = {
        "id": job_id,  # the hooks get the payload only
        "photo_ids": body.photo_ids,
        "formats": formats,  # fixed here, whatever the scan or album says by then
        "options": body.options.model_dump(),
        "next": 0,
        "files": [],
        "failed": [],
    }
    db.add(Job(id=job_id, kind=KIND, payload=payload))
    db.commit()
    return {"job_id": job_id}


def _job(db: Session, job_id: str) -> Job:
    if (job := db.get(Job, job_id)) is None or job.kind != KIND:
        raise HTTPException(404, "job_not_found")
    return job


def _files(job: Job) -> list[tuple[Path, os.stat_result]] | None:
    """The files of a finished job; None when one of them is not there any more."""
    folder = _folder(Settings.from_env().data, job.payload["id"])
    try:
        return [(folder / name, (folder / name).stat()) for name in job.payload["files"]]
    except FileNotFoundError:
        return None


def _name(job: Job) -> str:
    """The one file's name, else that of the ZIP (the time of the job, UTC)."""
    if len(files := job.payload["files"]) == 1:
        return str(files[0])
    return f"immascan-{datetime.fromisoformat(job.created_at):%Y%m%d-%H%M}.zip"


@router.get("/{job_id}")
def get_download(job_id: str, db: Db) -> DownloadOut:
    job = _job(db, job_id)
    files = _files(job) if job.status == JobStatus.DONE else None
    return DownloadOut(
        status=JobStatus(job.status),
        error=job.error,
        progress=job.progress,
        ready=files is not None,
        count=None if files is None else len(files),
        size=None if files is None else sum(st.st_size for _, st in files),
        name=None if files is None else _name(job),
        failed=job.payload["failed"],
    )


def _zip(files: list[tuple[Path, os.stat_result]]) -> Iterator[bytes]:
    """A stored ZIP. A file that has gone meanwhile raises, so the response breaks off and the
    browser never gets a ZIP that looks whole and is not."""
    pipe = _Pipe()
    with zipfile.ZipFile(pipe, "w") as z:
        for path, st in files:
            mtime = datetime.fromtimestamp(st.st_mtime, UTC).isoformat()
            with path.open("rb") as f, z.open(_entry(path.name, st.st_size, mtime), "w") as w:
                while block := f.read(BLOCK):
                    w.write(block)
                    yield pipe.take()
    yield pipe.take()


@router.get("/{job_id}/file")
def download_file(job_id: str, db: Db) -> StreamingResponse:
    job = _job(db, job_id)  # paths come from the job's row only, never from the request
    if job.status != JobStatus.DONE:
        raise HTTPException(409, "download_not_ready")
    if (files := _files(job)) is None:
        raise HTTPException(410, "download_gone")
    headers = _headers(_name(job))
    if len(files) > 1:
        return StreamingResponse(_zip(files), media_type="application/zip", headers=headers)
    [(path, st)] = files
    try:
        handle = path.open("rb")  # open now: a sweep in the middle cannot cut it short
    except FileNotFoundError:
        raise HTTPException(410, "download_gone") from None

    def body() -> Iterator[bytes]:
        with handle:
            while block := handle.read(BLOCK):
                yield block

    return StreamingResponse(
        body(),
        media_type="application/octet-stream",
        headers=headers | {"Content-Length": str(st.st_size)},
    )
