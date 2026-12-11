"""Import of scan files. The request body is streamed to disk part by part (never held in memory)
and each file is checked for size and magic bytes on the way in. Decoding (header read, pixel
limit) happens in the worker: one `import` job per accepted file."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine, new_id
from immascan_api.imaging import HEAD, MAGIC, open_image
from immascan_api.jobs import HANDLERS, JobError, JobLost, JobOut
from immascan_api.models import Job
from immascan_api.photo_meta import album_ref
from immascan_api.scans import ingest

router = APIRouter(prefix="/api/imports", tags=["imports"], dependencies=[Depends(require_session)])
IMAGE_MAGIC = tuple(m for m, _ in MAGIC)
PIXEL_LIMIT = 200_000_000  # imports only: a scan the user asked for is kept at any size


@dataclass
class Upload:
    id: str
    name: str
    path: Path
    size: int = 0
    head: bytes = b""
    error: str | None = None


def clean_name(raw: str) -> str | None:
    """The file name only, printable, bounded: it is shown in the UI and may reach exports."""
    name = "".join(c for c in re.split(r"[\\/]", raw)[-1] if c.isprintable()).strip()
    return name[:255] or None


async def receive(
    request: Request, folder: Path, limit: int, magic: tuple[bytes, ...] = IMAGE_MAGIC
) -> list[Upload]:
    """Stream the multipart body into `folder/<id>.part` files. Parts without a file name are
    ignored; a file over `limit` bytes or not starting with one of `magic` gets `error` and is
    deleted.
    shortcut: an oversized file is still read to the end (discarded), upgrade to dropping the
    connection if that matters; disk writes are 64 KiB blocking calls on the event loop."""
    ctype, params = parse_options_header(request.headers.get("content-type"))
    if ctype != b"multipart/form-data" or not params.get(b"boundary"):
        raise HTTPException(422, "invalid_upload")
    uploads: list[Upload] = []
    state: dict[str, bytes] = {"field": b"", "value": b""}
    headers: dict[bytes, bytes] = {}
    current: Upload | None = None
    out = None

    def drop(up: Upload, code: str) -> None:
        nonlocal out
        up.error = code
        if out:
            out.close()
            out = None
        up.path.unlink(missing_ok=True)

    def header_end() -> None:
        headers[state["field"].lower()] = state["value"]
        state.update(field=b"", value=b"")

    def headers_finished() -> None:
        nonlocal current, out
        _, disp = parse_options_header(headers.get(b"content-disposition"))
        headers.clear()
        current = None
        if b"filename" in disp:
            up_id = new_id()
            current = Upload(
                up_id, disp[b"filename"].decode("utf-8", "replace"), folder / f"{up_id}.part"
            )
            uploads.append(current)
            out = current.path.open("wb")

    def data(chunk: bytes, start: int, end: int) -> None:
        if current is None or current.error:
            return
        piece = chunk[start:end]
        current.size += len(piece)
        if current.size > limit:
            return drop(current, "file_too_large")
        if len(current.head) < HEAD:
            current.head += piece[: HEAD - len(current.head)]
        assert out is not None
        out.write(piece)

    def part_end() -> None:
        nonlocal out
        if current is None or current.error:
            return
        if out:
            out.close()
            out = None
        if not current.head.startswith(magic):
            drop(current, "unsupported_file_type")

    def field(chunk: bytes, start: int, end: int) -> None:
        state["field"] += chunk[start:end]

    def value(chunk: bytes, start: int, end: int) -> None:
        state["value"] += chunk[start:end]

    parser = MultipartParser(
        params[b"boundary"],
        {
            "on_header_field": field,
            "on_header_value": value,
            "on_header_end": header_end,
            "on_headers_finished": headers_finished,
            "on_part_data": data,
            "on_part_end": part_end,
        },
    )
    try:
        async for chunk in request.stream():
            parser.write(chunk)
        parser.finalize()
        if out:  # the body ended inside a file
            raise HTTPException(422, "invalid_upload")
    except BaseException as e:  # a half-received batch leaves nothing behind
        if out:
            out.close()
        for up in uploads:
            up.path.unlink(missing_ok=True)
        if isinstance(e, MultipartParseError):
            raise HTTPException(422, "invalid_upload") from e
        raise
    return uploads


def import_job(payload: dict[str, Any]) -> None:
    """Job handler (worker process): header read, pixel limit, scans row. A refused file is
    deleted."""
    settings = Settings.from_env()
    path = settings.data / payload["path"]
    engine = make_engine(settings.data / "immascan.db")
    try:
        with Session(engine) as db:
            try:
                img = open_image(path)
                if img.width * img.height > PIXEL_LIMIT:
                    raise JobError("image_too_large")
                ingest(
                    db,
                    settings.data,
                    path,
                    source="import",
                    original_name=payload["name"] or None,
                    scan_id=payload["scan_id"],
                    auto_colour=payload.get("auto_colour"),
                    album_id=payload.get("album_id"),
                    job=payload,
                )
            except JobLost:  # the file is the input of the run that owns the job now
                raise
            except JobError:
                path.unlink(missing_ok=True)
                raise
    finally:
        engine.dispose()


HANDLERS["import"] = import_job


class ImportItem(BaseModel):
    name: str | None
    job: JobOut | None = None
    error: str | None = None


class ImportOut(BaseModel):
    items: list[ImportItem]


def queue(
    db: Session,
    folder: Path,
    uploads: list[Upload],
    auto_colour: bool | None = None,
    album_id: str | None = None,
) -> ImportOut:
    items = []
    for up in uploads:
        name = clean_name(up.name)
        if up.error:
            items.append(ImportItem(name=name, error=up.error))
            continue
        ext = next(e for m, e in MAGIC if up.head.startswith(m))
        final = folder / f"{up.id}{ext}"
        up.path.replace(final)
        job = Job(
            kind="import",
            payload={
                "path": f"scans/{up.id}{ext}",
                "name": name or "",
                "scan_id": up.id,
                "auto_colour": auto_colour,
                "album_id": album_id,
            },
        )
        try:
            db.add(job)
            db.commit()
        except BaseException:  # no job, so nobody would ever pick the file up
            final.unlink(missing_ok=True)
            raise
        items.append(ImportItem(name=name, job=JobOut.model_validate(job)))
    return ImportOut(items=items)


@router.post("", status_code=202)
async def create_import(
    request: Request, db: Db, auto_colour: bool | None = None, album_id: str | None = None
) -> ImportOut:
    album = album_ref(db, album_id)  # before the upload is read
    settings = Settings.from_env()
    folder = settings.data / "scans"
    folder.mkdir(parents=True, exist_ok=True)
    uploads = await receive(request, folder, settings.max_upload_mb * 1024 * 1024)
    if not uploads:
        raise HTTPException(422, "no_files")
    return await run_in_threadpool(queue, db, folder, uploads, auto_colour, album)
