from pathlib import Path
from typing import Annotated, Any, Literal

import pyvips
from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import escl, sane
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine, new_id
from immascan_api.jobs import HANDLERS, JobError, JobOut
from immascan_api.models import Job, Scan, Scanner
from immascan_api.scanners import get_scanner, http_error, options_for

# Loaders libvips flags as untrusted (ImageMagick, ...) stay off; the rest is checked by name below.
pyvips.block_untrusted_set(True)
LOADERS = {"jpegload", "pngload", "tiffload"}
MAGIC = (  # classic TIFF only: BigTIFF is not on the allow-list
    (b"\xff\xd8\xff", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"II*\x00", ".tif"),
    (b"MM\x00*", ".tif"),
)
HEAD = 8  # longest magic
PREVIEW_SIDE = 1600  # long side in px, at most ~100 dpi when the scan's dpi is known

router = APIRouter(prefix="/api/scans", tags=["scans"], dependencies=[Depends(require_session)])


class ScanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    source: str
    original_name: str | None
    dpi: int | None
    width: int
    height: int
    bit_depth: int | None
    status: str
    created_at: str


class ScanPage(BaseModel):
    items: list[ScanOut]
    next_cursor: str | None


class ScanRequest(BaseModel):
    scanner_id: str
    dpi: int
    mode: Literal["color", "gray", "lineart"]


def open_image(path: Path) -> pyvips.Image:
    """Open `path` lazily (header only) if it is a JPEG, PNG or TIFF. The magic bytes are checked
    first because libvips sniffs content and would run any other trusted loader (gif, svg, ...)."""
    try:
        with path.open("rb") as f:
            head = f.read(HEAD)
    except OSError as e:
        raise JobError("unsupported_image") from e
    if not any(head.startswith(m) for m, _ in MAGIC):
        raise JobError("unsupported_image")
    try:
        img = pyvips.Image.new_from_file(str(path), access="sequential")
        loader = str(img.get("vips-loader"))
    except pyvips.Error as e:
        raise JobError("unsupported_image") from e
    if loader.removesuffix("_source").removesuffix("_buffer") not in LOADERS:
        raise JobError("unsupported_image")
    return img


def save_scan(
    db: Session,
    data: Path,
    path: Path,
    *,
    source: str,
    dpi: int | None = None,
    original_name: str | None = None,
    scan_id: str | None = None,
) -> Scan:
    """Record the image at `path` (inside `data`) as a new scan. Only the header is read.
    Raises JobError (`unsupported_image`); the caller decides what that means."""
    img = open_image(path)
    width, height = img.width, img.height
    depth = img.get("bits-per-sample") if img.get_typeof("bits-per-sample") else 8
    scan = Scan(
        source=source,
        original_name=original_name,
        path=str(path.relative_to(data)),
        dpi=dpi,
        width=width,
        height=height,
        bit_depth=depth,
    )
    if scan_id:
        scan.id = scan_id
    db.add(scan)
    db.commit()
    return scan


def preview_path(path: Path, scan_id: str) -> Path:
    return path.with_name(f"{scan_id}.preview.jpg")


def make_preview(path: Path, scan_id: str, dpi: int | None) -> None:
    """JPEG preview next to the scan (shrink-on-load, long side <= 1600 px, ~100 dpi). Runs in
    the worker right after the scan is saved. Raises pyvips.Error for an undecodable file."""
    img = open_image(path)
    side = PREVIEW_SIDE
    if dpi:
        side = max(1, min(side, max(img.width, img.height) * 100 // dpi))
    tmp = path.with_name(f"{scan_id}.{new_id()}.preview.jpg")  # the suffix picks the saver
    try:
        # no_rotate: the preview keeps the scan's geometry, so later rectangles match both
        pyvips.Image.thumbnail(
            str(path), side, height=side, size="down", no_rotate=True
        ).write_to_file(str(tmp), Q=85, strip=True)
        tmp.replace(preview_path(path, scan_id))
    finally:
        tmp.unlink(missing_ok=True)


def ingest(db: Session, data: Path, path: Path, **kw: Any) -> Scan:
    """`save_scan` plus the preview. An image that passes the header read but does not decode is
    not kept: the row goes (the caller deletes the file). Raises JobError."""
    scan = save_scan(db, data, path, **kw)
    try:
        make_preview(path, scan.id, scan.dpi)
    except pyvips.Error as e:
        db.delete(scan)
        db.commit()
        raise JobError("unsupported_image") from e
    return scan


def scan_job(payload: dict[str, Any]) -> None:
    """Job handler (worker process): scan, store the bytes as received, insert the row."""
    settings = Settings.from_env()
    dpi, mode = int(payload["dpi"]), str(payload["mode"])
    engine = make_engine(settings.data / "immascan.db")
    try:
        with Session(engine) as db:
            if (scanner := db.get(Scanner, payload["scanner_id"])) is None:
                raise JobError("scanner_not_found")
            scan_id = new_id()
            (settings.data / "scans").mkdir(parents=True, exist_ok=True)
            target = settings.data / "scans" / scan_id
            if scanner.kind == "sane":
                path = sane.scan(scanner.sane_device or "", dpi, mode, target)
            else:
                path = escl.scan(scanner.url or "", scanner.tls_verify, dpi, mode, target)
            try:
                if scanner.kind != "sane":  # the device sets the size: no more than the platen
                    img = open_image(path)
                    if img.width * img.height * 3 > escl.max_scan_bytes(
                        scanner.capabilities or {}, dpi
                    ):
                        raise JobError("scan_failed")
                ingest(db, settings.data, path, source="scan", dpi=dpi, scan_id=scan_id)
            except JobError as e:  # not a usable image: nothing to keep
                path.unlink(missing_ok=True)
                raise JobError("scan_failed") from e
    finally:
        engine.dispose()


HANDLERS["scan"] = scan_job


@router.post("", status_code=202)
def start_scan(body: ScanRequest, db: Db) -> JobOut:
    scanner = get_scanner(db, body.scanner_id)
    try:
        opts = options_for(scanner)
    except JobError as e:
        raise http_error(e) from e
    if body.dpi not in opts["resolutions"] or body.mode not in opts["modes"]:
        raise HTTPException(422, "invalid_scan_options")
    job = Job(kind="scan", payload=body.model_dump())
    db.add(job)
    db.commit()
    return JobOut.model_validate(job)


@router.get("")
def list_scans(
    db: Db, limit: Annotated[int, Query(ge=1, le=200)] = 50, cursor: str | None = None
) -> ScanPage:
    """Newest first (UUIDv7 ids); `cursor` is the last id seen."""
    stmt = select(Scan).order_by(Scan.id.desc()).limit(limit + 1)
    if cursor:
        stmt = stmt.where(Scan.id < cursor)
    rows = list(db.scalars(stmt))
    page = rows[:limit]
    return ScanPage(
        items=[ScanOut.model_validate(s) for s in page],
        next_cursor=page[-1].id if len(rows) > limit else None,
    )


@router.get("/{scan_id}")
def get_scan(scan_id: str, db: Db) -> ScanOut:
    if (scan := db.get(Scan, scan_id)) is None:
        raise HTTPException(404, "scan_not_found")
    return ScanOut.model_validate(scan)


@router.get("/{scan_id}/preview")
def preview(scan_id: str, db: Db) -> FileResponse:
    """The JPEG preview the import or scan job made."""
    if (scan := db.get(Scan, scan_id)) is None:
        raise HTTPException(404, "scan_not_found")
    out = preview_path(Settings.from_env().data / scan.path, scan.id)
    if not out.exists():
        raise HTTPException(404, "preview_not_ready")
    return FileResponse(
        out, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"}
    )
