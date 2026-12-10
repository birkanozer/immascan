from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from starlette.exceptions import HTTPException

from immascan_api import escl, sane
from immascan_api.auth import require_session
from immascan_api.db import Db
from immascan_api.jobs import JobError
from immascan_api.models import Scanner

router = APIRouter(
    prefix="/api/scanners", tags=["scanners"], dependencies=[Depends(require_session)]
)


class ScannerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    kind: Literal["sane", "escl_manual"]
    name: str


class NewScanner(BaseModel):
    url: str
    allow_self_signed: bool = False


def http_error(e: JobError) -> HTTPException:
    """A scanner failure as an API error; the code is the JobError message."""
    invalid = str(e) in ("scanner_tls_untrusted", "invalid_scanner_url")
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


def options_for(scanner: Scanner) -> dict[str, Any]:
    if scanner.kind == "sane":
        return sane.options(scanner.sane_device or "")
    return escl.options(scanner.capabilities or {})


def get_scanner(db: Db, scanner_id: str) -> Scanner:
    if (scanner := db.get(Scanner, scanner_id)) is None:
        raise HTTPException(404, "scanner_not_found")
    return scanner


@router.get("")
def list_scanners(db: Db) -> list[ScannerOut]:
    # shortcut: `scanimage -L` runs on every call (seconds with network backends), upgrade to a
    # cached scan + refresh button if the Scan page feels slow.
    listing = sane.list_devices()
    rows = list(db.scalars(select(Scanner).order_by(Scanner.id)))
    if listing is not None:  # a failed listing keeps the rows: ids must survive a timeout
        found = dict(listing)
        known = {r.sane_device for r in rows if r.kind == "sane"}
        for r in rows:  # SANE rows mirror what is plugged in now; scans do not reference them
            if r.kind == "sane":
                if r.sane_device in found:
                    r.name = found[r.sane_device]
                else:
                    db.delete(r)
        db.add_all(
            Scanner(kind="sane", sane_device=dev, name=name)
            for dev, name in found.items()
            if dev not in known
        )
        db.commit()
    return [ScannerOut.model_validate(r) for r in db.scalars(select(Scanner).order_by(Scanner.id))]


@router.post("", status_code=201)
def add_scanner(body: NewScanner, db: Db) -> ScannerOut:
    url = normalize_url(body.url)
    if db.scalar(select(Scanner.id).where(Scanner.url == url)):
        raise HTTPException(409, "scanner_exists")
    verify = True
    while True:
        try:
            caps = escl.capabilities(url, verify)
            break
        except JobError as e:
            # TLS verification is dropped for this device only, and only on the user's say-so
            if str(e) == "scanner_tls_untrusted" and body.allow_self_signed and verify:
                verify = False
                continue
            raise http_error(e) from e
    scanner = Scanner(
        kind="escl_manual", name=caps["make_model"], url=url, tls_verify=verify, capabilities=caps
    )
    db.add(scanner)
    db.commit()
    return ScannerOut.model_validate(scanner)


@router.get("/{scanner_id}/options")
def scanner_options(scanner_id: str, db: Db) -> dict[str, Any]:
    try:
        return options_for(get_scanner(db, scanner_id))
    except JobError as e:
        raise http_error(e) from e


@router.delete("/{scanner_id}", status_code=204)
def delete_scanner(scanner_id: str, db: Db) -> None:
    db.delete(get_scanner(db, scanner_id))
    db.commit()
