"""Scanner driver onboarding (m12): the user uploads official Epson Scan 2 files, which are kept
only when their sha256 is on the allowlist (adding a version is a reviewed code change). They stay
in /data/drivers/files and are never redistributed. The preparation container
(drivers_prepare.py) reads that folder (read-only) on the next `docker compose up -d` and writes
the driver to the `drivers` volume, which the app mounts read-only at /drivers; the app cannot
restart containers itself. The licence flag and a retry request live next to the files, the only
place both containers see."""

import contextlib
import hashlib
import ipaddress
import json
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from immascan_api import outbound
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import now
from immascan_api.imports import Upload, clean_name, receive

router = APIRouter(prefix="/api/drivers", tags=["drivers"], dependencies=[Depends(require_session)])
ALLOWLIST: list[dict[str, Any]] = json.loads(
    Path(__file__).with_name("drivers_allowlist.json").read_text()
)
BY_SHA = {e["sha256"]: e for e in ALLOWLIST}
MAGIC = (b"\x1f\x8b", b"!<arch>\n")  # gzip (bundle, source), ar (a single deb)
LOG_LINES = 20
LICENCE = "plugin-licence-accepted"
RETRY = "retry-preparation"  # its content changes per request; prep remembers the last one


def root() -> Path:
    return Settings.from_env().data / "drivers"


def files_dir() -> Path:
    return root() / "files"


def accepted_files() -> list[str]:
    files = files_dir()
    return sorted(p.name for p in files.iterdir() if p.name in BY_SHA) if files.is_dir() else []


def retry_token() -> str | None:
    try:
        return (files_dir() / RETRY).read_text()
    except OSError:
        return None


def network_conf() -> Path:
    """Epson Scan 2's list of network scanners, in the HOME that sane.py gives `scanimage`."""
    return root() / "home" / ".epsonscan2" / "Network" / "epsonscan2.conf"


def network_ips() -> list[str]:
    try:
        lines = network_conf().read_text().splitlines()
    except OSError:
        return []
    return [x.strip() for x in lines if x.strip() and not x.startswith("[")]


def licence_accepted() -> bool:
    return (files_dir() / LICENCE).is_file()


def status() -> dict[str, Any]:
    """What the preparation container last did: absent | prepared | failed, plus whether the
    files, the licence choice or a retry request changed since (then a restart is needed)."""
    out = Settings.from_env().drivers / "epsonscan2"
    try:
        manifest = json.loads((out / "manifest.json").read_text())
    except OSError, ValueError:
        manifest = {}
    state = manifest.get("status") if manifest.get("status") in ("prepared", "failed") else "absent"
    tail: list[str] = []
    if state == "failed":
        with contextlib.suppress(OSError):
            tail = (out / "prepare.log").read_text(errors="replace").splitlines()[-LOG_LINES:]
    return {
        "state": state,
        "version": manifest.get("version"),
        "arch": manifest.get("arch"),
        "plugin": bool(manifest.get("plugin")),
        "prepared_at": manifest.get("prepared_at"),
        "log_tail": tail,
        "restart_needed": manifest.get("inputs", []) != accepted_files()
        or bool(manifest.get("licence")) != licence_accepted()
        or manifest.get("retry") != retry_token(),
    }


class DriverFile(BaseModel):
    sha256: str
    name: str
    version: str
    arch: str
    kind: str


class DriversOut(BaseModel):
    allowlist: list[dict[str, Any]]
    files: list[DriverFile]
    licence_accepted: bool
    status: dict[str, Any]
    network: list[str]


class UploadItem(BaseModel):
    name: str | None
    result: Literal["accepted", "duplicate", "unknown"] | None = None
    file: DriverFile | None = None
    error: str | None = None


class UploadOut(BaseModel):
    items: list[UploadItem]


class Licence(BaseModel):
    accepted: bool


class Network(BaseModel):
    ips: list[str]


def file_out(sha: str) -> DriverFile:
    e = BY_SHA[sha]
    return DriverFile(sha256=sha, **{k: e[k] for k in ("name", "version", "arch", "kind")})


@router.get("")
def get_drivers() -> DriversOut:
    return DriversOut(
        allowlist=ALLOWLIST,
        files=[file_out(s) for s in accepted_files()],
        licence_accepted=licence_accepted(),
        status=status(),
        network=network_ips(),
    )


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def keep(uploads: list[Upload]) -> UploadOut:
    """Hash each upload; an allowlisted one moves to files/<sha256>, anything else is deleted."""
    files = files_dir()
    files.mkdir(parents=True, exist_ok=True)
    items = []
    for up in uploads:
        item = UploadItem(name=clean_name(up.name), error=up.error)
        if not up.error:
            sha = sha256(up.path)
            entry = BY_SHA.get(sha)
            if entry is None or entry["size"] != up.size:
                item.result = "unknown"
            elif (files / sha).exists():
                item.result, item.file = "duplicate", file_out(sha)
            else:
                up.path.replace(files / sha)
                item.result, item.file = "accepted", file_out(sha)
        up.path.unlink(missing_ok=True)
        items.append(item)
    return UploadOut(items=items)


@router.post("/files")
async def upload_files(request: Request) -> UploadOut:
    incoming = root() / "incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    limit = max(e["size"] for e in ALLOWLIST)
    uploads = await receive(request, incoming, limit, MAGIC)
    if not uploads:
        raise HTTPException(422, "no_files")
    return await run_in_threadpool(keep, uploads)


@router.delete("/files/{sha}", status_code=204)
def delete_file(sha: str) -> None:
    if sha not in BY_SHA or not (path := files_dir() / sha).is_file():
        raise HTTPException(404, "driver_file_not_found")
    path.unlink()


@router.put("/licence", status_code=204)
def set_licence(body: Licence) -> None:
    """The user's acceptance of Epson's plugin licence (EULA); the preparation container installs
    the non-free plugin only while this flag exists."""
    flag = files_dir() / LICENCE
    if body.accepted:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.touch()
    else:
        flag.unlink(missing_ok=True)


@router.put("/network", status_code=204)
def set_network(body: Network) -> None:
    """IPv4 addresses of Epson network scanners (scanned through the plugin); `scanimage` then
    lists each as `epsonscan2:networkscanner:esci2:network:<ip>`. LAN addresses only."""
    ips: list[str] = []
    for raw in body.ips:
        try:
            ip = ipaddress.IPv4Address(raw.strip())
        except ValueError:
            raise HTTPException(422, "invalid_scanner_url") from None
        if not any(ip in n for n in outbound.LAN):
            raise HTTPException(422, "invalid_scanner_url")
        if str(ip) not in ips:
            ips.append(str(ip))
    conf = network_conf()
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text("[Network]\n" + "".join(f"{ip}\n" for ip in ips))


@router.post("/retry", status_code=204)
def retry() -> None:
    """Ask for one more preparation with the same files: a failure is not retried on its own
    (a source build takes long), so the next `docker compose up -d` runs it again."""
    files_dir().mkdir(parents=True, exist_ok=True)
    (files_dir() / RETRY).write_text(now())
