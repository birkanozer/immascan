from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import escl, sane
from immascan_api.auth import require_session
from immascan_api.db import Db
from immascan_api.jobs import JobError
from immascan_api.models import Scanner

router = APIRouter(
    prefix="/api/scanners", tags=["scanners"], dependencies=[Depends(require_session)]
)


Mode = Literal["color", "gray", "lineart"]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class Presets(BaseModel):
    """The Scan page's defaults for this scanner (None: its own default). Checked by shape only:
    the scanner may be off when they are saved; a scan checks them against the device."""

    model_config = ConfigDict(extra="forbid")
    dpi: Annotated[int, Field(ge=50, le=9600)] | None = None
    mode: Mode | None = None
    auto_colour: bool | None = None  # None follows the setting


class ScannerOut(BaseModel):
    id: str
    kind: Literal["sane", "escl_manual"]
    name: str
    model: str  # what the device calls itself
    device: str  # SANE device name or eSCL URL: tells two scanners of one model apart
    presets: Presets


class Detected(BaseModel):
    device: str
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
    sane_device: str | None = None  # re-pick a SANE scanner's device (USB replug)


def out(r: Scanner) -> ScannerOut:
    return ScannerOut(
        id=r.id,
        kind=r.kind,  # type: ignore[arg-type]
        name=r.name,
        model=(r.capabilities or {}).get("make_model") or r.name,
        device=r.sane_device or r.url or "",
        presets=Presets.model_validate(r.presets or {}),
    )


def http_error(e: JobError) -> HTTPException:
    """A scanner failure as an API error; the code is the JobError message."""
    invalid = str(e) in ("scanner_tls_untrusted", "invalid_scanner_url")
    if str(e) == "scanner_device_missing":  # a state the user fixes in Settings, not a failure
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


def options_for(db: Session, scanner: Scanner) -> dict[str, Any]:
    """The device's options. A SANE scanner that fails and is no longer listed under its device
    name (a USB replug renames it) raises `scanner_device_missing`: the user re-picks it in
    Settings (or `rebind`). Reads only; never changes the row."""
    if scanner.kind != "sane":
        return escl.options(scanner.capabilities or {})
    try:
        return sane.options(scanner.sane_device or "")
    except JobError:
        listing = sane.list_devices()
        if listing is not None and scanner.sane_device not in dict(listing):
            raise JobError("scanner_device_missing") from None
        raise


def _bound(db: Session) -> set[str | None]:
    return set(db.scalars(select(Scanner.sane_device).where(Scanner.kind == "sane")))


def rebind_target(db: Session, scanner: Scanner) -> str | None:
    """The device a replugged SANE scanner moved to: only when it is the one added scanner of
    its model missing from the listing and exactly one unadded device of that model is listed."""
    model = (scanner.capabilities or {}).get("make_model")
    listing = sane.list_devices()
    if listing is None or scanner.kind != "sane":
        return None
    listed = dict(listing)
    known = _bound(db)
    rows = db.scalars(select(Scanner).where(Scanner.kind == "sane"))
    missing = [r for r in rows if (r.capabilities or {}).get("make_model") == model]
    missing = [r for r in missing if r.sane_device not in listed]
    found = [d for d, m in listing if m == model and d not in known]
    if [r.id for r in missing] != [scanner.id] or len(found) != 1:
        return None
    return found[0]


def get_scanner(db: Db, scanner_id: str) -> Scanner:
    if (scanner := db.get(Scanner, scanner_id)) is None:
        raise HTTPException(404, "scanner_not_found")
    return scanner


@router.get("")
def list_scanners(db: Db) -> list[ScannerOut]:
    """The scanners the user added in Settings (detection is `/detected`)."""
    return [out(r) for r in db.scalars(select(Scanner).order_by(Scanner.id))]


@router.get("/detected")
def detected(db: Db) -> list[Detected]:
    """SANE devices plugged in now (or reachable through a driver) that are not added yet."""
    listing = sane.list_devices()
    if listing is None:
        raise HTTPException(502, "scanner_unreachable")
    known = _bound(db)
    return [Detected(device=d, model=m) for d, m in listing if d not in known]


@router.post("", status_code=201)
def add_scanner(body: NewScanner, db: Db) -> ScannerOut:
    if (body.url is None) == (body.sane_device is None):
        raise HTTPException(422, "invalid_scanner")
    if body.sane_device is not None:
        found = dict(sane.list_devices() or [])
        if body.sane_device not in found:
            raise HTTPException(422, "scanner_not_detected")
        if body.sane_device in _bound(db):
            raise HTTPException(409, "scanner_exists")
        model = found[body.sane_device]
        scanner = Scanner(
            kind="sane",
            sane_device=body.sane_device,
            name=body.name or model,
            capabilities={"make_model": model},
        )
    else:
        scanner = _new_escl(db, body.url or "", body.allow_self_signed, body.name)
    db.add(scanner)
    db.commit()
    return out(scanner)


def _new_escl(db: Session, raw: str, allow_self_signed: bool, name: str | None) -> Scanner:
    url = normalize_url(raw)
    if db.scalar(select(Scanner.id).where(Scanner.url == url)):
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
    return Scanner(
        kind="escl_manual",
        name=name or caps["make_model"],
        url=url,
        tls_verify=verify,
        capabilities=caps,
    )


@router.patch("/{scanner_id}")
def patch_scanner(scanner_id: str, body: ScannerPatch, db: Db) -> ScannerOut:
    scanner = get_scanner(db, scanner_id)
    if body.name is not None:
        scanner.name = body.name
    if body.presets is not None:
        scanner.presets = body.presets.model_dump()
    if body.sane_device is not None and body.sane_device != scanner.sane_device:
        if scanner.kind != "sane":
            raise HTTPException(422, "invalid_scanner")
        if body.sane_device in _bound(db):
            raise HTTPException(409, "scanner_exists")
        if body.sane_device not in dict(sane.list_devices() or []):
            raise HTTPException(422, "scanner_not_detected")
        scanner.sane_device = body.sane_device
    db.commit()
    return out(scanner)


@router.post("/{scanner_id}/rebind")
def rebind(scanner_id: str, db: Db) -> ScannerOut:
    """Find a replugged USB scanner again, on the user's request: only when the match is
    unambiguous (`rebind_target`), else 409 `scanner_device_ambiguous` (pick it by hand)."""
    scanner = get_scanner(db, scanner_id)
    if (device := rebind_target(db, scanner)) is None:
        raise HTTPException(409, "scanner_device_ambiguous")
    scanner.sane_device = device
    db.commit()
    return out(scanner)


@router.get("/{scanner_id}/options")
def scanner_options(scanner_id: str, db: Db) -> dict[str, Any]:
    try:
        return options_for(db, get_scanner(db, scanner_id))
    except JobError as e:
        raise http_error(e) from e


@router.delete("/{scanner_id}", status_code=204)
def delete_scanner(scanner_id: str, db: Db) -> None:
    db.delete(get_scanner(db, scanner_id))
    db.commit()
