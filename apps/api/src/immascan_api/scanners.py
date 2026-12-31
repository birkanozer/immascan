from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import escl, mdns, sane
from immascan_api.auth import require_session
from immascan_api.db import Db
from immascan_api.jobs import JobError
from immascan_api.models import Album, Job, JobStatus, Scanner, ScannerPath

router = APIRouter(
    prefix="/api/scanners", tags=["scanners"], dependencies=[Depends(require_session)]
)


Mode = Literal["color", "gray", "lineart"]
PathLabel = Literal["epsonscan2_usb", "epsonscan2_network", "sane", "escl"]
LABELS: tuple[PathLabel, ...] = ("epsonscan2_usb", "epsonscan2_network", "sane", "escl")
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class Presets(BaseModel):
    """The Scan page's defaults for this scanner (None: its own default). Checked by shape only:
    the scanner may be off when they are saved; a scan checks them against the device."""

    model_config = ConfigDict(extra="forbid")
    dpi: Annotated[int, Field(ge=50, le=9600)] | None = None
    mode: Mode | None = None
    auto_colour: bool | None = None  # None follows the setting


class ScannerPathOut(BaseModel):
    id: str
    kind: Literal["sane", "escl_manual"]
    label: PathLabel
    preferred: bool


class ScannerOut(BaseModel):
    id: str
    kind: Literal["sane", "escl_manual"]
    name: str
    model: str  # what the device calls itself
    presets: Presets
    paths: list[ScannerPathOut]


class Detected(BaseModel):
    device: str
    model: str


class Discovered(BaseModel):
    url: str
    model: str


class NewScanner(BaseModel):
    """An eSCL scanner by `url`, or a detected SANE device by `sane_device`."""

    model_config = ConfigDict(extra="forbid")
    url: str | None = None
    sane_device: str | None = None
    allow_self_signed: bool = False
    name: Name | None = None


class ScannerPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name | None = None
    presets: Presets | None = None


class PathRebindIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sane_device: str | None = None  # None: auto-match; else re-pick this specific device


class MergeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    other: str
    keep: Literal["this", "other"]


def path_rank(kind: str, sane_device: str | None) -> int:
    """Fixed preference order: Epson Scan 2 USB, Epson Scan 2 network, other SANE, eSCL."""
    if kind == "sane":
        dev = sane_device or ""
        if dev.startswith("epsonscan2:"):
            return 1 if ":network:" in dev else 0
        return 2
    return 3


def rank(path: ScannerPath) -> int:
    return path_rank(path.kind, path.sane_device)


def path_label(path: ScannerPath) -> PathLabel:
    return LABELS[rank(path)]


def ordered_paths(db: Session, scanner_id: str) -> list[ScannerPath]:
    rows = list(db.scalars(select(ScannerPath).where(ScannerPath.scanner_id == scanner_id)))
    return sorted(rows, key=lambda p: (rank(p), p.id))


def out(r: Scanner, paths: list[ScannerPath]) -> ScannerOut:
    ordered = sorted(paths, key=lambda p: (rank(p), p.id))
    first = ordered[0]
    model = next((m for p in ordered if (m := (p.capabilities or {}).get("make_model"))), r.name)
    return ScannerOut(
        id=r.id,
        kind=first.kind,  # type: ignore[arg-type]
        name=r.name,
        model=model,
        presets=Presets.model_validate(r.presets or {}),
        paths=[
            ScannerPathOut(
                id=p.id,
                kind=p.kind,  # type: ignore[arg-type]
                label=path_label(p),
                preferred=i == 0,
            )
            for i, p in enumerate(ordered)
        ],
    )


def is_lossless(path: ScannerPath) -> bool:
    """Whether a scan over this way is a lossless file (eSCL: by its stored capabilities)."""
    return path.kind == "sane" or not escl.LOSSLESS.isdisjoint(
        (path.capabilities or {}).get("formats") or ()
    )


def lossless_ways(paths: list[ScannerPath]) -> list[ScannerPath]:
    """The ways for a scan that is to be lossless: without the JPEG-only ones, unless the scanner
    has no other."""
    return [p for p in paths if is_lossless(p)] or paths


class DeviceMissing(JobError):
    """`scanner_device_missing` naming the way to repair: the first SANE way whose device left."""

    def __init__(self, path_id: str) -> None:
        super().__init__("scanner_device_missing")
        self.path_id = path_id


class Problem(HTTPException):
    """An API error with extra problem members (ids and codes only, never sentences)."""

    def __init__(self, status: int, code: str, **extra: str) -> None:
        super().__init__(status, code)
        self.extra = extra


def http_error(e: JobError) -> HTTPException:
    """A scanner failure as an API error; the code is the JobError message."""
    invalid = str(e) in ("scanner_tls_untrusted", "invalid_scanner_url")
    if str(e) == "scanner_device_missing":  # a state the user fixes in Settings, not a failure
        return Problem(
            409, str(e), **({"missing_path": e.path_id} if isinstance(e, DeviceMissing) else {})
        )
    if str(e) == "scanner_lossless_unavailable":  # the user plugs it in or takes JPEG
        return HTTPException(409, str(e))
    return HTTPException(422 if invalid else 502, str(e))


def normalize_url(raw: str) -> str:
    """`http(s)://host[:port][/path]/eSCL`, no credentials, query or fragment."""
    u = urlsplit(raw.strip())
    try:
        u.port  # noqa: B018  # raises ValueError on a bad port
    except ValueError:
        raise HTTPException(422, "invalid_scanner_url") from None
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise HTTPException(422, "invalid_scanner_url")
    path = u.path.rstrip("/")
    if not path.lower().endswith("/escl"):
        path += "/eSCL"
    return f"{u.scheme}://{u.netloc}{path}"


def sync_escl_serial(db: Session, path: ScannerPath, caps: dict[str, Any]) -> None:
    """Store a reported eSCL serial on `path` when it was NULL or changed. Never auto-merges."""
    serial = caps.get("serial")
    if isinstance(serial, str) and (serial := serial.strip()) and path.serial != serial:
        path.serial = serial
        db.commit()


UNREACHABLE_ERRORS = frozenset({"scanner_unreachable", "scanner_device_missing"})


def is_unreachable(code: str) -> bool:
    """Whether a path error means the device could not be reached via this path (eligible for
    fallback), rather than a scan, option, TLS, or image failure."""
    return code in UNREACHABLE_ERRORS


def options_for_path(path: ScannerPath) -> dict[str, Any]:
    """One path's options. eSCL reads stored capabilities without contacting the device; SANE
    queries the device and raises `scanner_device_missing` when it fails and is no longer listed."""
    if path.kind != "sane":
        return escl.options(path.capabilities or {})
    return sane.options(path.sane_device or "")


def options_for(
    db: Session, scanner: Scanner, check_missing: bool = True, lossless: bool = False
) -> dict[str, Any]:
    """Options from the first way that works, plus `missing_path`: the id of the first SANE way
    whose device is no longer listed (a replugged USB scanner), or None, so Settings can offer
    the repair even when an eSCL way still answers. A scan start skips that check: the SANE
    listing takes seconds and the scan itself falls back past a missing way. `lossless`: only
    `lossless_ways` count, `scanner_lossless_unavailable` when just a JPEG-only one is left."""
    every = ordered_paths(db, scanner.id)
    if not every:
        raise JobError("scanner_not_found")
    paths = lossless_ways(every) if lossless else every
    want = check_missing and any(p.kind == "sane" for p in paths)
    listing = sane.list_devices() if want else None
    listed = None if listing is None else dict(listing)
    missing: str | None = None
    result: dict[str, Any] | None = None
    last: JobError | None = None
    for path in paths:
        if path.kind == "sane" and listed is not None and path.sane_device not in listed:
            missing = missing or path.id
            last = JobError("scanner_device_missing")
            continue
        if result is not None:
            continue  # only the missing check is left
        try:
            result = options_for_path(path)
        except JobError as e:
            if not is_unreachable(str(e)):
                raise
            last = e
            if str(e) == "scanner_device_missing":
                missing = missing or path.id
    if result is None:
        if len(paths) < len(every):
            raise JobError("scanner_lossless_unavailable")
        if missing is not None:  # the repair is the useful answer, whatever the other ways did
            raise DeviceMissing(missing)
        assert last is not None
        raise last
    return {**result, "missing_path": missing}


def _commit_path(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "scanner_exists") from None


def _bound(db: Session) -> set[str | None]:
    return set(db.scalars(select(ScannerPath.sane_device).where(ScannerPath.kind == "sane")))


def _scanner_by_serial(db: Session, serial: str | None) -> Scanner | None:
    if not serial:
        return None
    sid = db.scalar(
        select(ScannerPath.scanner_id)
        .where(ScannerPath.serial == serial)
        .order_by(ScannerPath.scanner_id)
        .limit(1)
    )
    return db.get(Scanner, sid) if sid is not None else None


def rebind_target(db: Session, path: ScannerPath) -> tuple[str, str | None] | None:
    """The (device, serial) a replugged SANE path moved to: matched by serial if unique, else only
    when it is the one added SANE path of its model missing from the listing and exactly one
    unadded device of that model is listed."""
    model = (path.capabilities or {}).get("make_model")
    listing = sane.discover()
    if listing is None or path.kind != "sane":
        return None
    listed = {d: m for d, m, _ in listing}
    if path.sane_device in listed:
        return None
    known = _bound(db)
    if path.serial:
        by_serial = [(d, ser) for d, _, ser in listing if ser == path.serial and d not in known]
        return by_serial[0] if len(by_serial) == 1 else None
    rows = db.scalars(select(ScannerPath).where(ScannerPath.kind == "sane"))
    missing = [r for r in rows if (r.capabilities or {}).get("make_model") == model]
    missing = [r for r in missing if r.sane_device not in listed]
    found = [(d, ser) for d, m, ser in listing if m == model and d not in known]
    if [r.id for r in missing] != [path.id] or len(found) != 1:
        return None
    return found[0]


def get_scanner(db: Db, scanner_id: str) -> Scanner:
    if (scanner := db.get(Scanner, scanner_id)) is None:
        raise HTTPException(404, "scanner_not_found")
    return scanner


def _get_path(db: Session, scanner_id: str, path_id: str) -> ScannerPath:
    get_scanner(db, scanner_id)
    path = db.get(ScannerPath, path_id)
    if path is None or path.scanner_id != scanner_id:
        raise HTTPException(404, "scanner_path_not_found")
    return path


@router.get("")
def list_scanners(db: Db) -> list[ScannerOut]:
    """The scanners the user added in Settings (detection is `/detected`)."""
    scanners = list(db.scalars(select(Scanner).order_by(Scanner.id)))
    by_scanner: dict[str, list[ScannerPath]] = {}
    for p in db.scalars(select(ScannerPath)):
        by_scanner.setdefault(p.scanner_id, []).append(p)
    return [out(r, by_scanner.get(r.id, [])) for r in scanners if by_scanner.get(r.id)]


@router.get("/detected")
def detected(db: Db) -> list[Detected]:
    """SANE devices plugged in now (or reachable through a driver) that are not added yet."""
    listing = sane.list_devices()
    if listing is None:
        raise HTTPException(502, "scanner_unreachable")
    known = _bound(db)
    return [Detected(device=d, model=m) for d, m in listing if d not in known]


@router.get("/discovered")
def discovered(db: Db) -> list[Discovered]:
    """eSCL scanners that answer mDNS and are not added yet: suggestions, added through
    `POST /api/scanners` like a typed address. Empty without the host network."""
    if not mdns.possible():
        return []
    # the same scanner whether it was added by address or host name, over http or https
    urls = db.scalars(select(ScannerPath.url).where(ScannerPath.url.is_not(None)))
    known = {(urlsplit(u).hostname or "").lower() for u in urls}
    return [
        Discovered(url=normalize_url(u), model=m)
        for u, m, host in mdns.discover()
        if not {(urlsplit(u).hostname or "").lower(), host.lower()} & known
    ]


def _attach_or_create(db: Session, name: str, path: ScannerPath) -> Scanner:
    if (existing := _scanner_by_serial(db, path.serial)) is not None:
        path.scanner_id = existing.id
        db.add(path)
        return existing
    scanner = Scanner(name=name)
    db.add(scanner)
    db.flush()
    path.scanner_id = scanner.id
    db.add(path)
    return scanner


@router.post("", status_code=201)
def add_scanner(body: NewScanner, db: Db) -> ScannerOut:
    if (body.url is None) == (body.sane_device is None):
        raise HTTPException(422, "invalid_scanner")
    if body.sane_device is not None:
        found = {d: (m, ser) for d, m, ser in (sane.discover() or [])}
        if body.sane_device not in found:
            raise HTTPException(422, "scanner_not_detected")
        if body.sane_device in _bound(db):
            raise HTTPException(409, "scanner_exists")
        model, serial = found[body.sane_device]
        path = ScannerPath(
            kind="sane",
            sane_device=body.sane_device,
            capabilities={"make_model": model},
            serial=serial,
        )
        scanner = _attach_or_create(db, body.name or model, path)
    else:
        scanner = _new_escl(db, body.url or "", body.allow_self_signed, body.name)
    _commit_path(db)
    return out(scanner, ordered_paths(db, scanner.id))


def _new_escl(db: Session, raw: str, allow_self_signed: bool, name: str | None) -> Scanner:
    url = normalize_url(raw)
    if db.scalar(select(ScannerPath.id).where(ScannerPath.url == url)):
        raise HTTPException(409, "scanner_exists")
    verify = True
    while True:
        try:
            caps = escl.capabilities(url, verify)
            break
        except JobError as e:
            # TLS verification is dropped for this device only, and only on the user's say-so
            if str(e) == "scanner_tls_untrusted" and allow_self_signed and verify:
                verify = False
                continue
            raise http_error(e) from e
    serial = caps.get("serial") if isinstance(caps.get("serial"), str) else None
    path = ScannerPath(
        kind="escl_manual",
        url=url,
        tls_verify=verify,
        capabilities=caps,
        serial=serial,
    )
    return _attach_or_create(db, name or caps["make_model"], path)


def _repick_sane_path(db: Session, path: ScannerPath, device: str) -> None:
    if path.kind != "sane":
        raise HTTPException(422, "invalid_scanner")
    if device == path.sane_device:
        return
    if device in _bound(db):
        raise HTTPException(409, "scanner_exists")
    found = {d: (m, ser) for d, m, ser in (sane.discover() or [])}
    if device not in found:
        raise HTTPException(422, "scanner_not_detected")
    path.sane_device = device
    path.serial = found[device][1]


@router.patch("/{scanner_id}")
def patch_scanner(scanner_id: str, body: ScannerPatch, db: Db) -> ScannerOut:
    scanner = get_scanner(db, scanner_id)
    if body.name is not None:
        scanner.name = body.name
    if body.presets is not None:
        scanner.presets = body.presets.model_dump()
    _commit_path(db)
    return out(scanner, ordered_paths(db, scanner.id))


@router.post("/{scanner_id}/merge")
def merge_scanners(scanner_id: str, body: MergeIn, db: Db) -> ScannerOut:
    """Merge `other` into this scanner: move its paths here, keep the chosen name and presets,
    repoint references to `other`, and delete `other`."""
    scanner = get_scanner(db, scanner_id)
    if body.other == scanner.id:
        raise HTTPException(422, "invalid_scanner")
    other = get_scanner(db, body.other)
    if body.keep == "other":
        scanner.name = other.name
        scanner.presets = other.presets
    db.execute(
        update(ScannerPath).where(ScannerPath.scanner_id == other.id).values(scanner_id=scanner.id)
    )
    for album in db.scalars(select(Album).where(Album.presets.is_not(None))):
        if isinstance(album.presets, dict) and album.presets.get("scanner_id") == other.id:
            album.presets = {**album.presets, "scanner_id": scanner.id}
    # queued jobs only: a running one writes its own payload (path meta) and would race this
    for job in db.scalars(select(Job).where(Job.kind == "scan", Job.status == JobStatus.QUEUED)):
        if isinstance(job.payload, dict) and job.payload.get("scanner_id") == other.id:
            job.payload = {**job.payload, "scanner_id": scanner.id}
    db.delete(other)
    db.commit()
    return out(scanner, ordered_paths(db, scanner.id))


@router.post("/{scanner_id}/paths/{path_id}/rebind")
def rebind_path(
    scanner_id: str, path_id: str, db: Db, body: PathRebindIn | None = None
) -> ScannerOut:
    """Auto-rebind or manually re-pick one specific SANE path of a scanner."""
    scanner = get_scanner(db, scanner_id)
    path = _get_path(db, scanner.id, path_id)
    if body is not None and body.sane_device is not None:
        _repick_sane_path(db, path, body.sane_device)
    else:
        if (target := rebind_target(db, path)) is None:
            raise HTTPException(409, "scanner_device_ambiguous")
        path.sane_device, path.serial = target
    _commit_path(db)
    return out(scanner, ordered_paths(db, scanner.id))


@router.get("/{scanner_id}/options")
def scanner_options(scanner_id: str, db: Db) -> dict[str, Any]:
    try:
        return options_for(db, get_scanner(db, scanner_id))
    except JobError as e:
        raise http_error(e) from e


class Connection(BaseModel):
    active: PathLabel | None  # the first way that answers
    lossless: bool  # whether that one gives a lossless file
    missed: list[PathLabel]  # the better ways that did not answer
    lossless_way: bool  # whether any way of this scanner is lossless


@router.get("/{scanner_id}/connection")
def connection(scanner_id: str, db: Db) -> Connection:
    """Which way a scan would go now. Unlike `/options` this contacts the eSCL device."""
    paths = ordered_paths(db, get_scanner(db, scanner_id).id)
    has_sane = any(p.kind == "sane" for p in paths)
    listed = dict(sane.list_devices() or []) if has_sane else {}
    missed: list[PathLabel] = []
    active: ScannerPath | None = None
    for p in paths:
        if (
            p.sane_device in listed
            if p.kind == "sane"
            else escl.reachable(p.url or "", p.tls_verify)
        ):
            active = p
            break
        missed.append(path_label(p))
    return Connection(
        active=path_label(active) if active else None,
        lossless=active is not None and is_lossless(active),
        missed=missed,
        lossless_way=any(map(is_lossless, paths)),
    )


@router.delete("/{scanner_id}/paths/{path_id}", status_code=204)
def delete_path(scanner_id: str, path_id: str, db: Db) -> None:
    """Remove one path from a scanner; removing its last path removes the scanner too."""
    scanner = get_scanner(db, scanner_id)
    path = _get_path(db, scanner.id, path_id)
    db.delete(path)
    db.flush()
    if not ordered_paths(db, scanner.id):
        db.delete(scanner)
    db.commit()


@router.delete("/{scanner_id}", status_code=204)
def delete_scanner(scanner_id: str, db: Db) -> None:
    db.delete(get_scanner(db, scanner_id))
    db.commit()
