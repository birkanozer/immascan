import gzip
import http.server
import io
import re
import threading
from collections.abc import Iterator
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient
from immascan_api import jobs, outbound, tiles
from immascan_api.db import new_id
from immascan_api.jobs import JobCancelled, JobError
from immascan_api.models import Job, Setting
from pmtiles.reader import MemorySource, Reader
from pmtiles.tile import (
    Compression,
    MagicNumberNotFound,
    TileType,
    tileid_to_zxy,
    zxy_to_tileid,
)
from pmtiles.writer import Writer
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_jobs import add_job, wait_for

BBOX = [28.0, 40.0, 30.0, 41.0]  # around Bursa
MAXZ = 4


def tile_payload(z: int, x: int, y: int) -> bytes:
    return f"tile {z}/{x}/{y}".encode() * 5


def make_archive(maxzoom: int = MAXZ) -> bytes:
    """A small clustered world archive: every tile of zoom 0..maxzoom with distinctive bytes."""
    out = io.BytesIO()
    w = Writer(out)
    for tid in range(zxy_to_tileid(maxzoom + 1, 0, 0)):
        w.write_tile(tid, tile_payload(*tileid_to_zxy(tid)))
    header = {
        "version": 3, "tile_type": TileType.MVT, "tile_compression": Compression.NONE,
        "min_lon_e7": -1800000000, "min_lat_e7": -850000000, "max_lon_e7": 1800000000,
        "max_lat_e7": 850000000, "center_zoom": 0, "center_lon_e7": 0, "center_lat_e7": 0,
    }  # fmt: skip
    w.finalize(header, {"name": "test world"})
    return out.getvalue()


class RangeHandler(http.server.BaseHTTPRequestHandler):
    blob = b""
    redirect: str | None = None  # answer every request with a redirect to this URL
    honour = True  # False: answer every request with the whole file, like a server without ranges

    def do_GET(self) -> None:
        if RangeHandler.redirect:
            self.send_response(302)
            self.send_header("Location", RangeHandler.redirect)
            self.end_headers()
            return
        m = re.match(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
        if not m or not RangeHandler.honour:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(self.blob)
            return
        a, b = int(m[1]), int(m[2])
        self.send_response(206)
        self.end_headers()
        self.wfile.write(self.blob[a : b + 1])

    def log_message(self, *_: object) -> None:
        pass


@pytest.fixture(scope="module")
def archive() -> bytes:
    return make_archive()


@pytest.fixture
def source(archive: bytes, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A local range server. Loopback is blocked for real; this process (not the job workers)
    lets it through."""
    monkeypatch.setattr(outbound, "_blocked", lambda ip: False)
    RangeHandler.blob, RangeHandler.honour = archive, True
    server = http.server.HTTPServer(("127.0.0.1", 0), RangeHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/world.pmtiles"
    server.shutdown()


def test_tile_range_covers_the_bbox() -> None:
    assert tiles.tile_range([-180, -85, 180, 85], 2) == (0, 3, 0, 3)
    x0, x1, y0, y1 = tiles.tile_range(BBOX, 4)
    assert (x0, x1, y0, y1) == (9, 9, 5, 6)  # 41N is just inside tile row 5, 40N inside row 6
    assert tiles.tile_range([-180, -89, 180, 89], 1) == (0, 1, 0, 1)  # clamped to web mercator


def test_extract_copies_exactly_the_tiles_in_the_bbox(archive: bytes, tmp_path: Path) -> None:
    get = MemorySource(archive)
    dest = tmp_path / "region.pmtiles"
    tiles.extract(get, dest, BBOX, MAXZ)
    reader = Reader(MemorySource(dest.read_bytes()))
    header = reader.header()
    assert (header["min_zoom"], header["max_zoom"]) == (0, MAXZ)
    assert header["min_lon_e7"] == 280000000 and header["max_lat_e7"] == 410000000
    assert reader.metadata() == {"name": "test world"}
    for z in range(MAXZ + 1):
        x0, x1, y0, y1 = tiles.tile_range(BBOX, z)
        for x in range(1 << z):
            for y in range(1 << z):
                inside = x0 <= x <= x1 and y0 <= y <= y1
                assert reader.get(z, x, y) == (tile_payload(z, x, y) if inside else None)


def inside(z: int) -> list[tuple[int, int, int]]:
    x0, x1, y0, y1 = tiles.tile_range(BBOX, z)
    return [(z, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def test_estimate_counts_tiles_and_bytes(archive: bytes) -> None:
    want = [t for z in range(MAXZ + 1) for t in inside(z)]
    n, size = tiles.estimate(MemorySource(archive), BBOX, MAXZ)
    assert n == len(want) > MAXZ + 1
    assert size == sum(len(tile_payload(*t)) for t in want)


def test_wanted_ids_limit() -> None:
    with pytest.raises(ValueError, match="region_too_large"):
        tiles.wanted_ids([-180, -85, 180, 85], 0, 12)


def test_unsupported_archives_are_refused(archive: bytes) -> None:
    broken = bytearray(archive)
    broken[96] = 0  # not clustered
    with pytest.raises(ValueError, match="unsupported_archive"):
        tiles.estimate(MemorySource(bytes(broken)), BBOX, 2)


def test_http_source_needs_range_support(source: str) -> None:
    get = tiles.http_source(source, "test")
    assert get(0, 7) == RangeHandler.blob[:7]
    RangeHandler.honour = False
    with pytest.raises(ValueError, match="range_unsupported"):
        get(0, 7)


def test_requires_session(anon_client: TestClient) -> None:
    anon_client.headers["X-ImmaScan"] = "1"
    for method, url in [
        ("get", "/api/tiles/regions"),
        ("post", "/api/tiles/regions"),
        ("get", "/tiles/x.pmtiles"),
        ("put", "/api/tiles/config"),
    ]:
        assert anon_client.request(method, url).status_code == 401


def region_body(**kw: object) -> dict[str, object]:
    return {"name": "Bursa", "bbox": BBOX, "maxzoom": MAXZ} | kw


def test_config_defaults_and_update(app_client: TestClient) -> None:
    assert app_client.get("/api/tiles/config").json() == {"online": True, "source_url": None}
    r = app_client.put(
        "/api/tiles/config", json={"online": False, "source_url": "http://x/y.pmtiles"}
    )
    assert r.json() == {"online": False, "source_url": "http://x/y.pmtiles"}
    assert app_client.put("/api/tiles/config", json={"source_url": "ftp://x"}).status_code == 422


def test_region_lifecycle_and_range_serving(
    app_client: TestClient, source: str, data_dir: Path
) -> None:
    app_client.put("/api/tiles/config", json={"online": False, "source_url": source})
    est = app_client.post("/api/tiles/estimate", json={"bbox": BBOX, "maxzoom": MAXZ}).json()
    assert est["tiles"] == 7 and est["bytes"] > 0

    # the job worker is another process, where loopback stays blocked: run the handler here
    tiles.extract_region(
        {"id": new_id(), "name": "Bursa", "bbox": BBOX, "maxzoom": MAXZ, "source_url": source}
    )
    [region] = app_client.get("/api/tiles/regions").json()["items"]
    assert region["name"] == "Bursa" and region["bbox"] == BBOX
    assert region["bytes"] == (data_dir / "tiles" / f"{region['id']}.pmtiles").stat().st_size
    assert not list((data_dir / "tiles").glob("*.part"))

    whole = app_client.get(f"/tiles/{region['id']}.pmtiles")
    assert whole.status_code == 200 and len(whole.content) == region["bytes"]
    part = app_client.get(f"/tiles/{region['id']}.pmtiles", headers={"Range": "bytes=0-6"})
    assert (part.status_code, part.content) == (206, b"PMTiles")

    assert app_client.delete(f"/api/tiles/regions/{region['id']}").status_code == 204
    assert app_client.get("/api/tiles/regions").json() == {"items": []}
    assert app_client.get(f"/tiles/{region['id']}.pmtiles").json()["detail"] == "region_not_found"
    assert not (data_dir / "tiles" / f"{region['id']}.pmtiles").exists()


def test_failed_extract_leaves_nothing(app_client: TestClient, source: str, data_dir: Path) -> None:
    app_client.put("/api/tiles/config", json={"source_url": source})
    RangeHandler.blob = b"not a pmtiles archive" * 20
    with pytest.raises(MagicNumberNotFound):
        tiles.extract_region(
            {"id": new_id(), "name": "x", "bbox": BBOX, "maxzoom": MAXZ, "source_url": source}
        )
    assert app_client.get("/api/tiles/regions").json() == {"items": []}
    assert not list((data_dir / "tiles").glob("*.part"))


def test_a_loopback_source_is_refused_when_saved_estimated_and_extracted(
    app_client: TestClient, source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()  # `source` let loopback through for this process: put the guard back
    r = app_client.put("/api/tiles/config", json={"source_url": source})
    assert (r.status_code, r.json()["detail"]) == (422, "tile_source_invalid")
    for bad in ("http://169.254.169.254/x.pmtiles", "http://[::1]/x.pmtiles"):  # leak-scan: allow
        assert app_client.put("/api/tiles/config", json={"source_url": bad}).status_code == 422
    # a setting stored before the check existed is caught on use
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.merge(Setting(key="maps", value={"online": False, "source_url": source}))
    est = app_client.post("/api/tiles/estimate", json={"bbox": BBOX, "maxzoom": MAXZ})
    assert (est.status_code, est.json()["detail"]) == (422, "tile_source_invalid")
    r = app_client.post("/api/tiles/regions", json=region_body())
    done = wait_for(app_client, r.json()["id"], "failed")
    assert done["error"] == "tile_source_invalid"


def test_source_redirects_are_not_followed(source: str) -> None:
    RangeHandler.redirect = "http://169.254.169.254/x"  # leak-scan: allow
    try:
        with pytest.raises(JobError, match="tile_source_invalid"):
            tiles.http_source(source, "test")(0, 7)
    finally:
        RangeHandler.redirect = None


def set_header(archive: bytes, **fields: int) -> bytes:
    """The archive with header fields changed: little-endian u64 at their PMTiles offsets."""
    at = {"root_length": 16, "metadata_length": 32, "leaf_directory_length": 48}
    out = bytearray(archive)
    for k, v in fields.items():
        out[at[k] : at[k] + 8] = v.to_bytes(8, "little")
    return bytes(out)


@pytest.mark.parametrize("field", ["root_length", "metadata_length"])
def test_oversized_header_lengths_are_refused(archive: bytes, field: str) -> None:
    got: list[tuple[int, int]] = []

    def get(offset: int, length: int) -> bytes:
        got.append((offset, length))
        return bytes(
            MemorySource(set_header(archive, **{field: tiles.MAX_DIR + 1}))(offset, length)
        )

    with pytest.raises(ValueError, match="archive_too_large"):
        tiles.estimate(get, BBOX, 2)
    assert got == [(0, 127)]  # nothing else was read


def test_the_total_leaf_size_in_the_header_is_not_a_limit(archive: bytes) -> None:
    """The real Protomaps planet build: leaf_directory_length is all leaves together (~350 MB);
    only one directory blob is capped (MAX_DIR), so a region of small leaves still extracts."""
    plain = tiles.estimate(MemorySource(archive), BBOX, 2)
    huge = set_header(archive, leaf_directory_length=354_563_960)
    assert tiles.estimate(MemorySource(huge), BBOX, 2) == plain


def test_the_directories_one_extract_reads_are_bounded(
    archive: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tiles, "MAX_DIRS_TOTAL", 8)  # smaller than the root directory
    with pytest.raises(ValueError, match="archive_too_large"):
        tiles.estimate(MemorySource(archive), BBOX, 2)


def test_a_read_longer_than_a_directory_is_refused(source: str) -> None:
    with pytest.raises(ValueError, match="archive_too_large"):
        tiles.http_source(source, "test")(0, tiles.MAX_DIR + 1)


def test_oversized_tile_entry_is_refused() -> None:
    out = io.BytesIO()
    w = Writer(out)
    w.write_tile(0, b"x" * (tiles.SPAN + 1))
    header = {
        "version": 3, "tile_type": TileType.MVT, "tile_compression": Compression.NONE,
        "min_lon_e7": -1800000000, "min_lat_e7": -850000000, "max_lon_e7": 1800000000,
        "max_lat_e7": 850000000, "center_zoom": 0, "center_lon_e7": 0, "center_lat_e7": 0,
    }  # fmt: skip
    w.finalize(header, {})
    with pytest.raises(ValueError, match="archive_too_large"):
        tiles.estimate(MemorySource(out.getvalue()), BBOX, 0)


def test_a_gzip_bomb_directory_or_metadata_is_refused() -> None:
    bomb = gzip.compress(bytes(tiles.MAX_INFLATED + 1), 9)
    assert len(bomb) < 1 << 20  # small on the wire, huge inflated
    with pytest.raises(ValueError, match="archive_too_large"):
        tiles.gunzip(bomb)
    with pytest.raises(ValueError, match="archive_too_large"):
        tiles.select(lambda o, n: bomb, {"root_offset": 0, "root_length": len(bomb)}, [1])
    assert tiles.gunzip(gzip.compress(b"ok")) == b"ok"
    two_members = gzip.compress(b"ok") + gzip.compress(bytes(tiles.MAX_INFLATED + 1), 9)
    for broken in (b"not gzip", gzip.compress(b"x" * 100)[:-9], two_members):
        with pytest.raises(ValueError, match="bad_archive"):
            tiles.gunzip(broken)


def test_a_body_longer_than_requested_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbound, "_resolve", lambda host: ["93.184.216.34"])  # leak-scan: allow
    monkeypatch.setattr(
        outbound,
        "client",
        lambda verify=True, timeout=30: httpx2.Client(
            transport=httpx2.MockTransport(lambda req: httpx2.Response(206, content=b"x" * 5000))
        ),
    )
    with pytest.raises(JobError, match="tile_source_invalid"):
        tiles.http_source("http://a.test/w.pmtiles", "test")(0, 100)


@pytest.mark.parametrize(
    "body",
    [
        region_body(bbox=[30, 40, 28, 41]),  # west > east
        region_body(bbox=[28, 40, 30]),
        region_body(bbox=[-181, 0, 10, 10]),
        region_body(bbox=[-180, -85, 180, 85], maxzoom=15),  # too many tiles
        region_body(maxzoom=16),
    ],
)
def test_bad_regions_are_rejected(app_client: TestClient, body: dict[str, object]) -> None:
    assert app_client.post("/api/tiles/regions", json=body).status_code == 422
    assert app_client.post("/api/tiles/estimate", json=body).status_code == 422


def test_default_source_probes_recent_builds(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    class Resp:
        def __enter__(self) -> Resp:
            return self

        def __exit__(self, *_: object) -> None:
            return None

    def fake(req: object, timeout: int) -> Resp:
        url = req.full_url  # type: ignore[attr-defined]
        seen.append(url)
        if len(seen) < 3:
            raise OSError("404")
        return Resp()

    monkeypatch.setattr(tiles, "_default", None)
    monkeypatch.setattr(tiles.urllib.request, "urlopen", fake)
    url = tiles.default_source()
    assert url == seen[2] and url.endswith(".pmtiles") and len(seen) == 3
    assert tiles.default_source() == url  # cached


def test_country_bbox_from_installed_pack(app_client: TestClient) -> None:
    assert app_client.get("/api/geo/packs/TR/bbox").json()["detail"] == "pack_not_found"
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.execute(
            tiles.text("INSERT INTO geo_packs(id, downloaded_at, rows) VALUES ('TR', 'x', 2)")
        )
        for lat, lon in ((36.0, 26.5), (42.0, 44.5)):
            s.execute(
                tiles.text(
                    "INSERT INTO geo_names(name, ascii, alt_names, admin1, country, lat, lon, "
                    "population, geonameid, pack) "
                    "VALUES ('a', 'a', '', '', '', :la, :lo, 0, 1, 'TR')"
                ),
                {"la": lat, "lo": lon},
            )
    assert app_client.get("/api/geo/packs/TR/bbox").json() == [26.5, 36.0, 44.5, 42.0]


def _region_payload(source: str, job_id: str, owner: str) -> dict[str, object]:
    return {
        "id": new_id(),
        "name": "Bursa",
        "bbox": BBOX,
        "maxzoom": MAXZ,
        "source_url": source,
        "_job": [job_id, owner],
    }


def test_extract_reports_progress_and_cancel_stops_at_next_report(
    app_client: TestClient,
    archive: bytes,
    source: str,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tiles, "GAP", 0)
    monkeypatch.setattr(tiles, "SPAN", 70)
    monkeypatch.setattr(jobs, "REPORT_SECONDS", 0.0)
    job_id = add_job(app_client, kind="tile_region", payload={}, status="running", owner="api:1")
    tile_base = tiles.open_source(MemorySource(archive))["tile_data_offset"]
    real_source = tiles.http_source
    tile_reqs = 0
    seen_progress: list[float] = []

    def spy_source(url: str, version: str) -> tiles.GetBytes:
        get = real_source(url, version)

        def wrapped(offset: int, length: int) -> bytes:
            nonlocal tile_reqs
            if offset >= tile_base:
                tile_reqs += 1
                if tile_reqs == 3:
                    p = app_client.get(f"/api/jobs/{job_id}").json()["progress"]
                    seen_progress.append(p)
                    assert app_client.post(f"/api/jobs/{job_id}/cancel").status_code == 200
            return get(offset, length)

        return wrapped

    monkeypatch.setattr(tiles, "http_source", spy_source)
    with pytest.raises(JobCancelled):
        tiles.extract_region(_region_payload(source, job_id, "api:1"))
    assert tile_reqs == 3  # stopped at the next report instead of fetching all 7 tiles
    assert seen_progress and 0.0 < seen_progress[0] < 1.0
    job = app_client.get(f"/api/jobs/{job_id}").json()
    assert (job["status"], job["error"]) == ("failed", "cancelled")
    assert 0.0 < job["progress"] < 1.0
    assert app_client.get("/api/tiles/regions").json() == {"items": []}
    assert list((data_dir / "tiles").iterdir()) == []


def test_cancel_during_last_chunk_leaves_no_region_or_file(
    app_client: TestClient,
    archive: bytes,
    source: str,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review Focus 1: cancelling while the last chunk is being written (even when `report` is
    throttled so `_copy` finishes) leaves no region row, no `.pmtiles`, and no `.part` file."""
    monkeypatch.setattr(tiles, "GAP", 0)
    monkeypatch.setattr(tiles, "SPAN", 70)
    monkeypatch.setattr(jobs, "REPORT_SECONDS", 60.0)
    job_id = add_job(app_client, kind="tile_region", payload={}, status="running", owner="api:1")
    tile_base = tiles.open_source(MemorySource(archive))["tile_data_offset"]
    real_source = tiles.http_source
    tile_reqs = 0

    def spy_source(url: str, version: str) -> tiles.GetBytes:
        get = real_source(url, version)

        def wrapped(offset: int, length: int) -> bytes:
            nonlocal tile_reqs
            if offset >= tile_base:
                tile_reqs += 1
                if tile_reqs == 7:
                    assert app_client.post(f"/api/jobs/{job_id}/cancel").status_code == 200
            return get(offset, length)

        return wrapped

    monkeypatch.setattr(tiles, "http_source", spy_source)
    with pytest.raises(JobCancelled):
        tiles.extract_region(_region_payload(source, job_id, "api:1"))
    assert tile_reqs == 7
    assert app_client.get("/api/tiles/regions").json() == {"items": []}
    assert list((data_dir / "tiles").iterdir()) == []


def test_lost_ownership_after_requeue_stops_tile_extract(
    app_client: TestClient,
    archive: bytes,
    source: str,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review Focus 2: a stale run that lost ownership after a re-queue stops at the next report
    without touching the new owner's job row or writing a region."""
    monkeypatch.setattr(tiles, "GAP", 0)
    monkeypatch.setattr(tiles, "SPAN", 70)
    monkeypatch.setattr(jobs, "REPORT_SECONDS", 0.0)
    job_id = add_job(app_client, kind="tile_region", payload={}, status="running", owner="w:1")
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    tile_base = tiles.open_source(MemorySource(archive))["tile_data_offset"]
    real_source = tiles.http_source
    tile_reqs = 0

    def spy_source(url: str, version: str) -> tiles.GetBytes:
        get = real_source(url, version)

        def wrapped(offset: int, length: int) -> bytes:
            nonlocal tile_reqs
            if offset >= tile_base:
                tile_reqs += 1
                if tile_reqs == 2:
                    with Session(engine) as s, s.begin():
                        s.get_one(Job, job_id).owner = "api:2"
            return get(offset, length)

        return wrapped

    monkeypatch.setattr(tiles, "http_source", spy_source)
    with pytest.raises(JobCancelled):
        tiles.extract_region(_region_payload(source, job_id, "w:1"))
    assert tile_reqs == 2
    assert app_client.get("/api/tiles/regions").json() == {"items": []}
    assert list((data_dir / "tiles").iterdir()) == []
    with Session(engine) as s:
        row = s.get_one(Job, job_id)
        assert (row.status, row.owner) == ("running", "api:2")


def test_extract_does_not_unlink_existing_final_on_integrity_error(
    app_client: TestClient, source: str, data_dir: Path
) -> None:
    from sqlalchemy.exc import IntegrityError

    rid = new_id()
    payload: dict[str, object] = {
        "id": rid,
        "name": "Bursa",
        "bbox": BBOX,
        "maxzoom": MAXZ,
        "source_url": source,
    }
    tiles.extract_region(payload)
    final = data_dir / "tiles" / f"{rid}.pmtiles"
    original = final.read_bytes()
    with pytest.raises(IntegrityError):
        tiles.extract_region(payload)
    assert final.exists() and final.read_bytes() == original
    assert [r["id"] for r in app_client.get("/api/tiles/regions").json()["items"]] == [rid]
    assert not list((data_dir / "tiles").glob("*.part"))


def test_cancel_after_tile_commit_returns_409_and_keeps_job_done(
    app_client: TestClient, source: str
) -> None:
    job_id = add_job(app_client, kind="tile_region", payload={}, status="running", owner="api:1")
    payload = _region_payload(source, job_id, "api:1")
    tiles.extract_region(payload)
    r = app_client.post(f"/api/jobs/{job_id}/cancel")
    assert (r.status_code, r.json()["detail"]) == (409, "job_already_finished")
    body = app_client.get(f"/api/jobs/{job_id}").json()
    assert (body["status"], body["progress"], body["error"]) == ("done", 1.0, None)
    assert [reg["id"] for reg in app_client.get("/api/tiles/regions").json()["items"]] == [
        payload["id"]
    ]
