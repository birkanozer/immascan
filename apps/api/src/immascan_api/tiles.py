"""Offline map regions: extract a bbox from a remote PMTiles archive (HTTP range requests) into
a local archive under `<data>/tiles/`, served with range support for MapLibre.

The extractor reads the source's directories, picks the tiles inside the bbox and copies only
those. It needs a clustered archive with gzip directories, which is what Protomaps builds are.
"""

import bisect
import json
import math
import os
import tempfile
import time
import urllib.request
import zlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from pmtiles.tile import (
    Compression,
    Entry,
    deserialize_directory,
    deserialize_header,
    zxy_to_tileid,
)
from pmtiles.writer import Writer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import jobs, outbound
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine, new_id
from immascan_api.jobs import JobCancelled, JobError
from immascan_api.models import GeoPack, Job, Setting, TileRegion

GetBytes = Callable[[int, int], bytes]
MAX_TILES = 1_000_000  # the writer keeps one entry per tile in memory (Pi)
GAP = 64 << 10  # tiles closer than this share one range request
SPAN = 8 << 20  # and one request never reads more than this (a tile entry is capped to it too)
MAX_DIR = 16 << 20  # root, leaf directory and metadata blobs of a remote archive, as stored
MAX_INFLATED = 64 << 20  # and as decompressed (a gzip bomb stays below this)
MAX_DIRS_TOTAL = (
    1 << 30
)  # all directory bytes one extract may read (the planet has ~350 MB of leaves)
OUTBOUND = outbound.Codes("tile_source_invalid", "tile_source_unreachable", "tile_source_invalid")
MAX_LAT = 85.0511

Bbox = Annotated[list[float], Field(min_length=4, max_length=4)]


# ---- extraction ---------------------------------------------------------------------------


def gunzip(data: bytes) -> bytes:
    """Inflate a gzip blob: over MAX_INFLATED is `archive_too_large`, broken is `bad_archive`."""
    d = zlib.decompressobj(31)
    try:
        out = d.decompress(data, MAX_INFLATED)
    except zlib.error:
        raise ValueError("bad_archive") from None
    if not d.eof:  # the cap was hit, or the stream is truncated
        raise ValueError("archive_too_large" if len(out) >= MAX_INFLATED else "bad_archive")
    if d.unused_data:  # a second gzip member would be inflated uncapped by the library parser
        raise ValueError("bad_archive")
    return out


def http_source(url: str, version: str) -> GetBytes:
    """Range reads from `url`: pinned to one checked address per request, redirects refused, the
    body read against the length asked for."""

    def get(offset: int, length: int) -> bytes:
        if not 0 < length <= MAX_DIR:  # lengths come from the remote header and directories
            raise ValueError("archive_too_large")
        headers = {
            "Range": f"bytes={offset}-{offset + length - 1}",
            "User-Agent": f"ImmaScan/{version}",
        }
        for attempt in range(3):
            try:
                with outbound.stream(url, headers, timeout=60, codes=OUTBOUND) as r:
                    if r.status_code != 206:
                        raise ValueError("range_unsupported")
                    deadline = time.monotonic() + 120
                    body = outbound.chunks(
                        r, deadline, length, OUTBOUND.unsupported, OUTBOUND.unreachable
                    )
                    data = b"".join(body)
                break
            except JobError as e:  # retry only a transient failure
                if str(e) != OUTBOUND.unreachable or attempt == 2:
                    raise
                time.sleep(1 + attempt)
        if len(data) != length:
            raise ValueError("short_read")
        return data

    return get


def tile_range(bbox: list[float], z: int) -> tuple[int, int, int, int]:
    n = 1 << z

    def x(lon: float) -> int:
        return min(n - 1, max(0, int((lon + 180) / 360 * n)))

    def y(lat: float) -> int:
        lat = min(MAX_LAT, max(-MAX_LAT, lat))
        return min(
            n - 1, max(0, int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n))
        )

    return x(bbox[0]), x(bbox[2]), y(bbox[3]), y(bbox[1])  # x0, x1, y0 (north), y1 (south)


def wanted_ids(bbox: list[float], minzoom: int, maxzoom: int) -> list[int]:
    ranges = [tile_range(bbox, z) for z in range(minzoom, maxzoom + 1)]
    if sum((x1 - x0 + 1) * (y1 - y0 + 1) for x0, x1, y0, y1 in ranges) > MAX_TILES:
        raise ValueError("region_too_large")
    ids = [
        zxy_to_tileid(z, x, y)
        for z, (x0, x1, y0, y1) in zip(range(minzoom, maxzoom + 1), ranges, strict=True)
        for x in range(x0, x1 + 1)
        for y in range(y0, y1 + 1)
    ]
    ids.sort()
    return ids


def select(get: GetBytes, header: Any, ids: list[int]) -> list[Entry]:
    """The source's tile entries for `ids` (sorted), one per id that exists in the archive."""
    out: list[Entry] = []
    read = 0

    def walk(offset: int, length: int, depth: int) -> None:
        nonlocal read
        read += length
        if depth > 3:
            raise ValueError("bad_archive")
        if read > MAX_DIRS_TOTAL:
            raise ValueError("archive_too_large")
        raw = get(offset, length)
        gunzip(raw)  # the library inflates without a limit: check the size first
        try:
            entries = deserialize_directory(raw)
        except EOFError:
            raise ValueError("bad_archive") from None
        for i, e in enumerate(entries):
            end = entries[i + 1].tile_id if i + 1 < len(entries) else ids[-1] + 1
            lo = bisect.bisect_left(ids, e.tile_id)
            if e.run_length == 0:  # pointer to a leaf directory covering [e.tile_id, end)
                if lo < bisect.bisect_left(ids, end):
                    walk(header["leaf_directory_offset"] + e.offset, e.length, depth + 1)
            else:
                if e.length > SPAN:
                    raise ValueError("archive_too_large")
                hi = bisect.bisect_left(ids, e.tile_id + e.run_length)
                out.extend(Entry(t, e.offset, e.length, 1) for t in ids[lo:hi])

    if ids:
        walk(header["root_offset"], header["root_length"], 0)
    out.sort(key=lambda e: e.tile_id)
    return out


def open_source(get: GetBytes) -> Any:
    header = deserialize_header(get(0, 127))
    # leaf_directory_length is the size of ALL leaf directories together (the planet build has
    # ~350 MB); each leaf read is capped by `http_source` (MAX_DIR), its inflated size by `gunzip`
    if max(header["root_length"], header["metadata_length"]) > MAX_DIR:
        raise ValueError("archive_too_large")
    if header["internal_compression"] != Compression.GZIP or not header["clustered"]:
        raise ValueError("unsupported_archive")
    return header


def estimate(get: GetBytes, bbox: list[float], maxzoom: int) -> tuple[int, int]:
    """Tiles and bytes an extract would copy (like `pmtiles extract --dry-run`)."""
    header = open_source(get)
    sel = select(get, header, wanted_ids(bbox, 0, maxzoom))
    return len(sel), sum({e.offset: e.length for e in sel}.values())


def extract(
    get: GetBytes,
    dest: Path,
    bbox: list[float],
    maxzoom: int,
    on_progress: Callable[[float], bool] | None = None,
) -> None:
    header = open_source(get)
    sel = select(get, header, wanted_ids(bbox, 0, maxzoom))
    if not sel:
        raise ValueError("region_empty")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp, dest.open("wb") as f:
        # the writer buffers tile data in a temp file; keep it on the data volume (/tmp may be RAM)
        tempfile.tempdir = tmp
        try:
            _copy(get, f, header, sel, bbox, on_progress)
        finally:
            tempfile.tempdir = None


def _copy(
    get: GetBytes,
    f: IO[bytes],
    header: Any,
    sel: list[Entry],
    bbox: list[float],
    on_progress: Callable[[float], bool] | None = None,
) -> None:
    base = header["tile_data_offset"]
    w = Writer(f)
    total = sum(e.length for e in sel) or 1
    done = 0
    i = 0
    while i < len(sel):  # one range request per run of nearby tiles
        start = end = sel[i].offset
        j = i
        while j < len(sel) and start <= sel[j].offset <= end + GAP:
            if sel[j].offset + sel[j].length - start > SPAN and j > i:
                break
            end = max(end, sel[j].offset + sel[j].length)
            j += 1
        chunk = get(base + start, end - start)
        for e in sel[i:j]:
            w.write_tile(e.tile_id, chunk[e.offset - start : e.offset - start + e.length])
            done += e.length
        if on_progress is not None and not on_progress(done / total):
            raise JobCancelled("cancelled")
        i = j
    out = dict(header)
    out.update(
        min_lon_e7=round(bbox[0] * 1e7), min_lat_e7=round(bbox[1] * 1e7),
        max_lon_e7=round(bbox[2] * 1e7), max_lat_e7=round(bbox[3] * 1e7),
        center_lon_e7=round((bbox[0] + bbox[2]) / 2 * 1e7),
        center_lat_e7=round((bbox[1] + bbox[3]) / 2 * 1e7),
    )  # fmt: skip
    w.finalize(out, json.loads(gunzip(get(header["metadata_offset"], header["metadata_length"]))))


def extract_region(payload: dict[str, Any]) -> None:
    """Job handler: extract into `<data>/tiles/<id>.pmtiles`, then record the region."""
    settings = Settings.from_env()
    folder = settings.data / "tiles"
    folder.mkdir(parents=True, exist_ok=True)
    rid: str = payload["id"]
    final = folder / f"{rid}.pmtiles"
    part = final.with_suffix(f".{os.getpid()}.part")
    created = False
    try:
        extract(
            http_source(payload["source_url"], settings.version),
            part,
            payload["bbox"],
            payload["maxzoom"],
            lambda f: jobs.report(payload, f),
        )
        engine = make_engine(settings.data / "immascan.db")
        try:
            with Session(engine) as s, s.begin():
                if not jobs.complete(s, payload):
                    raise JobCancelled("cancelled")
                size = part.stat().st_size
                s.add(
                    TileRegion(
                        id=rid,
                        name=payload["name"],
                        bbox=payload["bbox"],
                        path=f"tiles/{rid}.pmtiles",
                        bytes=size,
                    )
                )
                s.flush()
                if not final.exists():
                    part.replace(final)
                    created = True
                else:  # an orphan from a crash between replace and commit already holds the name
                    part.unlink(missing_ok=True)
        finally:
            engine.dispose()
    except BaseException:
        part.unlink(missing_ok=True)
        if created:
            final.unlink(missing_ok=True)
        raise


jobs.HANDLERS["tile_region"] = extract_region


# ---- API ----------------------------------------------------------------------------------

router = APIRouter(tags=["tiles"], dependencies=[Depends(require_session)])

_default: tuple[float, str] | None = None


def default_source() -> str:
    """Latest daily Protomaps build that exists (they drop old ones, so probe back a week).

    shortcut: this and `estimate` do slow outbound work inside the request (up to 7 HEADs; a
    directory walk), which holds a threadpool worker for a while on a slow link. Fine for one
    user; upgrade by turning the estimate into a job."""
    global _default
    if _default and time.monotonic() - _default[0] < 3600:
        return _default[1]
    for days in range(1, 8):
        day = datetime.now(UTC) - timedelta(days=days)
        url = f"https://build.protomaps.com/{day:%Y%m%d}.pmtiles"
        try:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "ImmaScan"})
            with urllib.request.urlopen(req, timeout=10):
                _default = (time.monotonic(), url)
                return url
        except OSError:
            continue
    raise HTTPException(502, "tile_source_unreachable")


class TileConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    online: bool = True  # draw the map from online tiles; off = use a downloaded region
    source_url: Annotated[str, Field(pattern=r"^https?://\S+$", max_length=300)] | None = None


def _config(db: Db) -> TileConfig:
    row = db.get(Setting, "maps")
    return TileConfig(**row.value) if row else TileConfig()


@router.get("/api/tiles/config")
def get_config(db: Db) -> TileConfig:
    return _config(db)


@router.put("/api/tiles/config")
def put_config(body: TileConfig, db: Db) -> TileConfig:
    if body.source_url:
        try:
            outbound.check(body.source_url, codes=OUTBOUND)
        except JobError as e:
            raise HTTPException(422, str(e)) from None
    db.merge(Setting(key="maps", value=body.model_dump()))
    db.commit()
    return body


class RegionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    bbox: list[float]
    bytes: int
    downloaded_at: str


@router.get("/api/tiles/regions")
def list_regions(db: Db) -> dict[str, list[RegionOut]]:
    rows = db.query(TileRegion).order_by(TileRegion.id)
    return {"items": [RegionOut.model_validate(r) for r in rows]}


class RegionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bbox: Bbox  # min lon, min lat, max lon, max lat; no crossing of the antimeridian
    maxzoom: int = Field(13, ge=0, le=15)

    def check(self) -> None:
        w, s, e, n = self.bbox
        if not (-180 <= w < e <= 180 and -MAX_LAT <= s < n <= MAX_LAT):
            raise HTTPException(422, "invalid_bbox")
        try:
            wanted_ids(self.bbox, 0, self.maxzoom)
        except ValueError:
            raise HTTPException(422, "region_too_large") from None


class RegionCreate(RegionIn):
    name: str = Field(min_length=1, max_length=100)


class Estimate(BaseModel):
    tiles: int
    bytes: int


def _source(db: Db) -> str:
    return _config(db).source_url or default_source()


@router.post("/api/tiles/estimate")
def estimate_region(body: RegionIn, db: Db) -> Estimate:
    body.check()
    source = _source(db)
    try:
        tiles, size = estimate(
            http_source(source, Settings.from_env().version), body.bbox, body.maxzoom
        )
    except ValueError as e:
        raise HTTPException(422, str(e) if str(e) in CODES else "tile_source_invalid") from None
    except JobError as e:
        raise HTTPException(422 if str(e) == OUTBOUND.invalid else 502, str(e)) from None
    except OSError:
        raise HTTPException(502, "tile_source_unreachable") from None
    return Estimate(tiles=tiles, bytes=size)


CODES = {"unsupported_archive", "region_empty", "region_too_large"}  # the rest: invalid


@router.post("/api/tiles/regions", status_code=202)
def create_region(body: RegionCreate, db: Db) -> jobs.JobOut:
    body.check()
    job = Job(
        kind="tile_region",
        payload={
            "id": new_id(),
            "name": body.name,
            "bbox": body.bbox,
            "maxzoom": body.maxzoom,
            "source_url": _source(db),
        },
    )
    db.add(job)
    db.commit()
    return jobs.JobOut.model_validate(job)


def _region(db: Db, rid: str) -> TileRegion:
    if (r := db.get(TileRegion, rid)) is None:
        raise HTTPException(404, "region_not_found")
    return r


@router.delete("/api/tiles/regions/{rid}", status_code=204)
def delete_region(rid: str, db: Db) -> None:
    r = _region(db, rid)
    path = Settings.from_env().data / r.path
    db.delete(r)
    db.commit()
    path.unlink(missing_ok=True)


@router.get("/tiles/{rid}.pmtiles")
def serve_region(rid: str, db: Db) -> FileResponse:
    """FileResponse answers HTTP Range requests, which the PMTiles client relies on."""
    path = Settings.from_env().data / _region(db, rid).path
    return FileResponse(path, media_type="application/octet-stream")


@router.get("/api/geo/packs/{pack}/bbox")
def pack_bbox(pack: str, db: Db) -> Bbox:
    """Bounding box of an installed pack, to start a region from a country. Overseas
    territories stretch it (France, USA); the user can edit the numbers."""
    if db.get(GeoPack, pack) is None:
        raise HTTPException(404, "pack_not_found")
    r = db.execute(
        text("SELECT min(lon), min(lat), max(lon), max(lat) FROM geo_names WHERE pack = :p"),
        {"p": pack},
    ).one()
    return [float(v) for v in r]
