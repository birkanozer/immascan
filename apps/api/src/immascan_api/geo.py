"""Offline place search: GeoNames packs imported into the FTS5 table `geo_names`, plus an
optional Nominatim server. The packs are CC BY 4.0 (credit shown in Settings -> Places)."""

import contextlib
import csv
import io
import json
import logging
import math
import os
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import zipfile
from collections import OrderedDict
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO, Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import jobs, outbound
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine, now
from immascan_api.jobs import JobCancelled, JobError
from immascan_api.models import GeoPack, Job, Place, Setting

log = logging.getLogger(__name__)

CITIES = ("cities500", "cities1000", "cities5000", "cities15000")
COUNTRIES = (  # noqa: SIM905
    "AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR "
    "BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ "
    "EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW "
    "GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY "
    "KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV "
    "MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY "
    "QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG "
    "TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS XK YE YT ZA "
    "ZM ZW"
).split()
PACKS = (*CITIES, *COUNTRIES)
# populated places, administrative areas, mountains, water, parks; skips streams, buildings, ...
FEATURES = frozenset("PATHL")
BATCH = 5000
MAX_DOWNLOAD = 1 << 30  # allCountries is not offered; the largest pack is far below this
UA = "ImmaScan/{}"

router = APIRouter(prefix="/api", tags=["geo"], dependencies=[Depends(require_session)])


# ---- import job (runs in a worker process) -------------------------------------------------


@contextlib.contextmanager
def _download(url: str, version: str) -> Iterator[tuple[Iterator[bytes], int | None]]:
    headers = {"User-Agent": UA.format(version)}
    if url.startswith("file:"):  # operator-set, the tests' fake server: no network involved
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as src:
            cl = src.headers.get("Content-Length")
            length = int(cl) if cl and cl.isdigit() else None
            yield iter(lambda: src.read(1 << 20), b""), length
    else:  # redirects are followed (a mirror may redirect) but every hop is checked
        with outbound.stream(url, headers, hops=3, timeout=60) as r:
            cl = r.headers.get("content-length")
            length = int(cl) if cl and cl.isdigit() else None
            deadline = time.monotonic() + 3600
            yield (
                outbound.chunks(r, deadline, MAX_DOWNLOAD, "download_too_large", "unreachable"),
                length,
            )


def _fetch(
    url: str,
    dest: Path,
    version: str,
    on_progress: Callable[[int, int | None], None] | None = None,
) -> None:
    # one part file per process: two imports share the lookup files, and replace is atomic
    part = dest.with_suffix(f"{dest.suffix}.{os.getpid()}.part")
    try:
        with _download(url, version) as (src, total), part.open("wb") as out:
            size = 0
            for chunk in src:
                size += len(chunk)
                if size > MAX_DOWNLOAD:
                    raise ValueError("download too large")
                out.write(chunk)
                if on_progress is not None:
                    on_progress(size, total)
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)


def _lookup(path: Path, key: int, value: int) -> dict[str, str]:
    with path.open(encoding="utf-8", newline="") as f:
        rows = csv.reader((ln for ln in f if not ln.startswith("#")), delimiter="\t")
        return {r[key]: r[value] for r in rows if len(r) > max(key, value)}


def _rows(raw: IO[bytes], pack: str, admin1: dict[str, str], countries: dict[str, str]) -> Any:
    for r in csv.reader(io.TextIOWrapper(raw, encoding="utf-8", newline=""), delimiter="\t"):
        if len(r) < 15 or r[6] not in FEATURES:
            continue
        yield (
            r[1],
            r[2],
            r[3],
            admin1.get(f"{r[8]}.{r[10]}", ""),
            countries.get(r[8], r[8]),
            float(r[4]),
            float(r[5]),
            int(r[14] or 0),
            int(r[0]),
            pack,
            r[6],  # feature class, last: the geo_names columns are the first nine
        )


def import_pack(payload: dict[str, Any]) -> None:
    """Download `<pack>.zip` and load it into `geo_names`. Batches commit separately so the
    API keeps its write lock free; the pack only counts as installed (geo_packs row) at the
    end, and a failed import removes its partial rows and keeps any older copy."""
    pack: str = payload["pack"]
    if pack not in PACKS:
        raise ValueError("unknown pack")

    def report(fraction: float) -> None:
        if not jobs.report(payload, fraction):
            raise JobCancelled("cancelled")

    settings = Settings.from_env()
    geo = settings.data / "geo"
    geo.mkdir(parents=True, exist_ok=True)
    zip_part = geo / f"{pack}.{os.getpid()}.part"
    try:
        _fetch(
            f"{settings.geonames_url}/{pack}.zip",
            zip_part,
            settings.version,
            lambda done, size: report(0.5 * done / size if size else 0.0),
        )
        for name in ("admin1CodesASCII.txt", "countryInfo.txt"):
            _fetch(
                f"{settings.geonames_url}/{name}",
                geo / name,
                settings.version,
                lambda _d, _s: report(0.5),
            )
        admin1 = _lookup(geo / "admin1CodesASCII.txt", 0, 1)
        countries = _lookup(geo / "countryInfo.txt", 0, 4)
        engine = make_engine(settings.data / "immascan.db")
        insert = (
            "INSERT INTO geo_names(name, ascii, alt_names, admin1, country, lat, lon, population, "
            "geonameid, pack) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        )
        insert_coords = (
            "INSERT OR REPLACE INTO geo_coords"
            "(pack, geonameid, name, admin1, country, lat, lon, population, feature_class) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        )
        # Staging pack id (never in geo_packs, so live lookups ignore it) keeps an existing pack's
        # rows intact if a re-import fails mid-way, without depending on FTS5 rowids (reused).
        staging = f"~{pack}"

        def name_rows(rows: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
            return [(*r[:9], staging) for r in rows]

        def coord_rows(rows: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
            return [(staging, r[8], r[0], r[3], r[4], r[5], r[6], r[7], r[10]) for r in rows]

        # New rows go in under the staging id, the old rows are swapped out in one short
        # transaction at the end: a failed import leaves the installed pack intact.
        with engine.begin() as c:
            c.exec_driver_sql("DELETE FROM geo_names WHERE pack = ?", (staging,))
            c.exec_driver_sql("DELETE FROM geo_coords WHERE pack = ?", (staging,))
        try:
            total, batch = 0, []
            with zipfile.ZipFile(zip_part) as zf:
                file_size = zf.getinfo(f"{pack}.txt").file_size or 1
                with zf.open(f"{pack}.txt") as raw:
                    for row in _rows(raw, pack, admin1, countries):
                        batch.append(row)
                        if len(batch) == BATCH:
                            with engine.begin() as c:
                                c.exec_driver_sql(insert, name_rows(batch))
                                c.exec_driver_sql(insert_coords, coord_rows(batch))
                            total, batch = total + len(batch), []
                            report(0.5 + 0.5 * raw.tell() / file_size)
            with Session(engine) as s, s.begin():
                if not jobs.complete(s, payload):
                    raise JobCancelled("cancelled")
                c = s.connection()
                if batch:
                    c.exec_driver_sql(insert, name_rows(batch))
                    c.exec_driver_sql(insert_coords, coord_rows(batch))
                total += len(batch)
                c.exec_driver_sql("DELETE FROM geo_names WHERE pack = ?", (pack,))
                c.exec_driver_sql("UPDATE geo_names SET pack = ? WHERE pack = ?", (pack, staging))
                c.exec_driver_sql("DELETE FROM geo_coords WHERE pack = ?", (pack,))
                c.exec_driver_sql("UPDATE geo_coords SET pack = ? WHERE pack = ?", (pack, staging))
                c.exec_driver_sql(
                    "INSERT OR REPLACE INTO geo_packs(id, downloaded_at, rows) VALUES (?, ?, ?)",
                    (pack, now(), total),
                )
                zip_part.replace(geo / f"{pack}.zip")
        except BaseException:
            with engine.begin() as c:
                c.exec_driver_sql("DELETE FROM geo_names WHERE pack = ?", (staging,))
                c.exec_driver_sql("DELETE FROM geo_coords WHERE pack = ?", (staging,))
            raise
        finally:
            engine.dispose()
    finally:
        zip_part.unlink(missing_ok=True)


jobs.HANDLERS["geo_pack"] = import_pack


# ---- packs API -----------------------------------------------------------------------------


class InstalledPack(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    downloaded_at: str
    rows: int


class Packs(BaseModel):
    available: tuple[str, ...]
    installed: list[InstalledPack]


@router.get("/geo/packs")
def list_packs(db: Db) -> Packs:
    rows = db.scalars(select(GeoPack).order_by(GeoPack.id))
    return Packs(available=PACKS, installed=[InstalledPack.model_validate(r) for r in rows])


@router.post("/geo/packs/{pack}", status_code=202)
def download_pack(pack: str, db: Db) -> jobs.JobOut:
    if pack not in PACKS:
        raise HTTPException(404, "pack_not_found")
    busy = db.scalar(
        select(Job.id).where(
            Job.kind == "geo_pack",
            Job.status.in_(("queued", "running")),
            Job.payload["pack"].as_string() == pack,
        )
    )
    if busy:
        raise HTTPException(409, "pack_busy")
    job = Job(kind="geo_pack", payload={"pack": pack})
    db.add(job)
    db.commit()
    return jobs.JobOut.model_validate(job)


@router.delete("/geo/packs/{pack}", status_code=204)
def delete_pack(pack: str, db: Db) -> None:
    if (row := db.get(GeoPack, pack)) is None:
        raise HTTPException(404, "pack_not_found")
    db.delete(row)  # first, so a search never sees half-deleted names
    db.commit()
    db.execute(text("DELETE FROM geo_coords WHERE pack = :p"), {"p": pack})
    db.execute(text("DELETE FROM geo_names WHERE pack = :p"), {"p": pack})
    db.commit()
    (Settings.from_env().data / "geo" / f"{pack}.zip").unlink(missing_ok=True)


# ---- search --------------------------------------------------------------------------------


class Candidate(BaseModel):
    name: str  # display text, also what is stored as the photo's place name
    lat: float
    lon: float
    source: str  # favourite | geonames | nominatim
    source_ref: str | None = None
    place_id: str | None = None  # set for favourites


class Candidates(BaseModel):
    items: list[Candidate]
    failed: list[str] = []  # providers that did not answer, e.g. ["nominatim"]


def fold(s: str) -> str:
    """Lowercase, drop diacritics, fold Turkish dotted/dotless i (NFKD leaves ı alone)."""
    s = unicodedata.normalize("NFKD", s.replace("İ", "I").replace("ı", "i"))
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def _display(*parts: str) -> str:
    out: list[str] = []
    for p in parts:
        if p and p not in out:
            out.append(p)
    return ", ".join(out)


def search_local(db: Db, q: str, limit: int) -> list[Candidate]:
    tokens = re.findall(r"\w+", fold(q))
    if not tokens:
        return []
    match = " ".join(f'"{t}"*' for t in tokens)
    rows = db.execute(
        text(
            "SELECT name, admin1, country, lat, lon, geonameid, "
            "lower(name) = :q OR lower(ascii) = :q AS exact, "
            "lower(name) LIKE :q || '%' OR lower(ascii) LIKE :q || '%' AS prefix "
            "FROM geo_names WHERE geo_names MATCH :m AND pack IN (SELECT id FROM geo_packs) "
            "ORDER BY exact DESC, prefix DESC, CAST(population AS INTEGER) DESC LIMIT :n"
        ),
        {"q": fold(q.strip()), "m": match, "n": limit * 3},
    )
    seen: set[int] = set()  # a place in two installed packs (cities + country) shows once
    items: list[Candidate] = []
    for r in rows:
        if r.geonameid in seen:
            continue
        seen.add(r.geonameid)
        items.append(
            Candidate(
                name=_display(r.name, r.admin1, r.country),
                lat=r.lat,
                lon=r.lon,
                source="geonames",
                source_ref=str(r.geonameid),
            )
        )
    return items[:limit]


# Nominatim: opt-in, one request per second, identifying User-Agent, results cached.
_nom_lock = threading.Lock()
_nom_last = 0.0
_nom_cache: OrderedDict[tuple[str, str], list[Candidate]] = OrderedDict()
_nom_rev_cache: OrderedDict[tuple[str, float, float], tuple[Candidate | None, str | None]] = (
    OrderedDict()
)
NOMINATIM_CACHE = 500
PLACE_NAME_MAX = 200  # keep in step with photo_meta.PlaceIn.name
NEAREST_RADIUS_KM = 25.0
KM_PER_DEG_LAT = 111.32
# shortcut: the cache lives in memory and is lost on restart, upgrade to a table if a user
# re-searches the same names across restarts often enough to matter.


NOMINATIM_DEFAULT = "https://nominatim.openstreetmap.org"  # public server: usage policy applies


def nominatim_config(db: Db) -> tuple[str, bool]:
    """(URL, enabled). The URL defaults to the public server; online search is off until the
    user turns it on. An install that saved a URL before the switch existed keeps it and counts
    as enabled."""
    value = (row.value or {}) if (row := db.get(Setting, "geocoder")) else {}
    url = value.get("nominatim_url")
    return url or NOMINATIM_DEFAULT, bool(value.get("nominatim_enabled", url is not None))


def _nominatim_cached[K, V](
    cache: OrderedDict[K, V],
    key: K,
    url: str,
    path: str,
    params: dict[str, Any],
    parse: Callable[[Any], V],
) -> V:
    """Shared Nominatim fetch: serialised 1 req/s lock, User-Agent, outbound guard, LRU cache."""
    global _nom_last
    with _nom_lock:  # holding it across the sleep and request is what serialises the 1 req/s
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        time.sleep(max(0.0, _nom_last + 1.0 - time.monotonic()))
        _nom_last = time.monotonic()
        query = urllib.parse.urlencode(params)
        headers = {"User-Agent": UA.format(Settings.from_env().version)}
        with outbound.stream(f"{url.rstrip('/')}{path}?{query}", headers, timeout=8) as r:
            deadline = time.monotonic() + 15
            data = b"".join(outbound.chunks(r, deadline, 1 << 20, "unsupported", "unreachable"))
        _nom_last = time.monotonic()  # a slow request may have arrived late: count from its end
        value = parse(json.loads(data))
        cache[key] = value
        if len(cache) > NOMINATIM_CACHE:
            cache.popitem(last=False)
        return value


def search_nominatim(url: str, q: str, limit: int) -> list[Candidate]:
    return _nominatim_cached(
        _nom_cache,
        (url, fold(q.strip())),
        url,
        "/search",
        {"q": q, "format": "jsonv2", "limit": limit},
        lambda rows: [
            Candidate(
                name=str(h["display_name"])[:PLACE_NAME_MAX],
                lat=float(h["lat"]),
                lon=float(h["lon"]),
                source="nominatim",
                source_ref=f"{h.get('osm_type', '')}{h.get('osm_id', '')}",
            )
            for h in rows
        ],
    )


@router.get("/geocode")
def geocode(
    db: Db, q: Annotated[str, Query(min_length=1, max_length=200)], online: bool = False
) -> Candidates:
    """Favourites first, then local GeoNames. Nominatim is added only for an explicit
    `online=true` (the user pressed Enter or "search online"): its policy forbids using it
    for search-as-you-type."""
    like = f"%{q.strip().replace('%', '').replace('_', '')}%"
    favs = db.scalars(select(Place).where(Place.name.ilike(like)).order_by(Place.name).limit(5))
    items = [
        Candidate(
            name=p.name,
            lat=p.lat,
            lon=p.lon,
            source="favourite",
            source_ref=p.source_ref,
            place_id=p.id,
        )
        for p in favs
    ]
    items += search_local(db, q, 10)
    failed: list[str] = []
    url, enabled = nominatim_config(db)
    if online and enabled:
        try:
            items += search_nominatim(url, q, 5)
        except Exception:
            log.warning("nominatim search failed", exc_info=True)
            failed.append("nominatim")
    return Candidates(items=items, failed=failed)


class Nearest(BaseModel):
    item: Candidate | None = None
    source: Literal["local", "nominatim"] | None = None
    offer_pack: str | None = None


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Equirectangular distance in km (accurate enough within 25 km, wraps at +/-180 deg)."""
    dlat = lat2 - lat1
    dlon = ((lon2 - lon1 + 180.0) % 360.0) - 180.0
    x = dlon * math.cos(math.radians((lat1 + lat2) * 0.5))
    return math.hypot(dlat, x) * KM_PER_DEG_LAT


def nearest_local(
    db: Db, lat: float, lon: float, radius_km: float = NEAREST_RADIUS_KM
) -> Candidate | None:
    """Nearest place in installed GeoNames packs within `radius_km` (default 25 km), using the
    indexed `geo_coords` bounding-box prefilter so a Pi never scans the FTS5 table. Prefers the
    closest place within the radius: GeoNames class P (a hamlet without a population figure
    too), or for rows without a class (packs installed before m28) `population > 0`; falls back
    to the closest row of any kind only when none exist."""
    dlat = radius_km / KM_PER_DEG_LAT
    min_lat, max_lat = max(-90.0, lat - dlat), min(90.0, lat + dlat)
    cos_lat = math.cos(math.radians(lat))
    if cos_lat < 1e-6 or (dlon := radius_km / (KM_PER_DEG_LAT * cos_lat)) >= 180.0:
        lon_ranges = [(-180.0, 180.0)]
    else:
        lo, hi = lon - dlon, lon + dlon
        if lo < -180.0:
            lon_ranges = [(-180.0, hi), (lo + 360.0, 180.0)]
        elif hi > 180.0:
            lon_ranges = [(lo, 180.0), (-180.0, hi - 360.0)]
        else:
            lon_ranges = [(lo, hi)]

    best_pop_d = radius_km
    best_pop_val = -1
    best_pop_row: Any = None
    best_any_d = radius_km
    best_any_row: Any = None
    for min_lon, max_lon in lon_ranges:
        rows = db.execute(
            text(
                "SELECT geonameid, name, admin1, country, lat, lon, population, feature_class "
                "FROM geo_coords "
                "WHERE pack IN (SELECT id FROM geo_packs) "
                "AND lat BETWEEN :min_lat AND :max_lat "
                "AND lon BETWEEN :min_lon AND :max_lon"
            ),
            {"min_lat": min_lat, "max_lat": max_lat, "min_lon": min_lon, "max_lon": max_lon},
        )
        for r in rows:
            d = _distance_km(lat, lon, float(r.lat), float(r.lon))
            if d > radius_km:
                continue
            pop = int(r.population or 0)
            if r.feature_class == "P" if r.feature_class else pop > 0:
                if (
                    best_pop_row is None
                    or d < best_pop_d - 1e-6
                    or (abs(d - best_pop_d) <= 1e-6 and pop > best_pop_val)
                ):
                    best_pop_d, best_pop_val, best_pop_row = d, pop, r
            elif best_any_row is None or d < best_any_d - 1e-6:
                best_any_d, best_any_row = d, r

    best_row = best_pop_row if best_pop_row is not None else best_any_row
    if best_row is None:
        return None
    return Candidate(
        name=_display(best_row.name, best_row.admin1, best_row.country),
        lat=float(best_row.lat),
        lon=float(best_row.lon),
        source="geonames",
        source_ref=str(best_row.geonameid),
    )


def reverse_nominatim(url: str, lat: float, lon: float) -> tuple[Candidate | None, str | None]:
    """Reverse-geocode via Nominatim `/reverse` (shares the 1 req/s lock and outbound guard).
    Returns `(candidate, country_code)` where `country_code` is an uppercase pack id in `COUNTRIES`
    or None."""

    def parse(h: Any) -> tuple[Candidate | None, str | None]:
        if not isinstance(h, dict) or h.get("error") or not h.get("display_name"):
            return None, None
        ref = f"{h.get('osm_type', '')}{h.get('osm_id', '')}" or None
        raw_addr = h.get("address")
        addr = raw_addr if isinstance(raw_addr, dict) else {}
        cc = str(addr.get("country_code", "")).upper()
        pack = cc if cc in COUNTRIES else None
        return (
            Candidate(
                name=str(h["display_name"])[:PLACE_NAME_MAX],
                lat=float(h.get("lat", lat)),
                lon=float(h.get("lon", lon)),
                source="nominatim",
                source_ref=ref,
            ),
            pack,
        )

    return _nominatim_cached(
        _nom_rev_cache,
        (url, round(lat, 4), round(lon, 4)),
        url,
        "/reverse",
        {"lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "format": "jsonv2", "zoom": 14},
        parse,
    )


@router.get("/places/nearest")
def nearest_place(
    db: Db,
    lat: Annotated[float, Query(ge=-90, le=90)],
    lon: Annotated[float, Query(ge=-180, le=180)],
    online: bool = False,
) -> Nearest:
    """Nearest known place within 25 km for a map click: installed GeoNames packs first, then
    Nominatim reverse lookup (when `online=true` and Nominatim is enabled in settings, offering
    that country's offline pack when not installed), else empty."""
    if local := nearest_local(db, lat, lon, NEAREST_RADIUS_KM):
        return Nearest(item=local, source="local", offer_pack=None)
    url, enabled = nominatim_config(db)
    if online and enabled:
        try:
            cand, cc = reverse_nominatim(url, lat, lon)
        except Exception:
            log.warning("nominatim reverse failed", exc_info=True)
            return Nearest()
        offer = cc if cc and db.get(GeoPack, cc) is None else None
        if cand is not None:
            return Nearest(item=cand, source="nominatim", offer_pack=offer)
        return Nearest(item=None, source=None, offer_pack=offer)
    return Nearest()


class GeoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # https://nominatim.openstreetmap.org (public, usage policy applies) or a self-hosted URL
    nominatim_url: Annotated[str, Field(pattern=r"^https?://\S+$", max_length=300)] | None = None
    nominatim_enabled: bool = False  # local-first: online place search is opt-in


@router.get("/geo/config")
def get_config(db: Db) -> GeoConfig:
    url, enabled = nominatim_config(db)
    return GeoConfig(nominatim_url=url, nominatim_enabled=enabled)


@router.put("/geo/config")
def put_config(body: GeoConfig, db: Db) -> GeoConfig:
    if body.nominatim_url:
        try:
            outbound.check(body.nominatim_url)
        except JobError as e:
            raise HTTPException(422, str(e)) from None
    db.merge(
        Setting(
            key="geocoder",
            value={
                "nominatim_url": body.nominatim_url,
                "nominatim_enabled": body.nominatim_enabled,
            },
        )
    )
    db.commit()
    return get_config(db)
