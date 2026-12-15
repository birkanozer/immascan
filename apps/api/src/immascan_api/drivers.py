"""Scanner driver onboarding (m12): the user uploads official Epson Scan 2 files, which are kept
only when their sha256 is on the allowlist (adding a version is a reviewed code change). They stay
in /data/drivers/files and are never redistributed. The drivers watcher (drivers_prepare.py, its
own container) reads that folder (read-only) within seconds of a change and writes the driver to
the `drivers` volume, which the app mounts read-only at /drivers; the app has no Docker control.
The licence flag and a retry request live next to the files, the only place both containers
see."""

import contextlib
import hashlib
import ipaddress
import json
import re
import time
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from immascan_api import drivers_prepare, outbound, sane
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, now
from immascan_api.imports import Upload, clean_name, receive
from immascan_api.models import ScannerPath

router = APIRouter(prefix="/api/drivers", tags=["drivers"], dependencies=[Depends(require_session)])
_ALLOW = json.loads(Path(__file__).with_name("drivers_allowlist.json").read_text())
FILES: list[dict[str, Any]] = _ALLOW["files"]
RELEASES: dict[str, list[str]] = _ALLOW["releases"]  # version -> supported USB ids
MODELS: dict[str, dict[str, str]] = _ALLOW["models"]  # hand-kept model -> USB id, with source
BRANDS: dict[str, dict[str, str]] = _ALLOW["brands"]  # name, driver, official site, status
BY_SHA = {e["sha256"]: e for e in FILES}
NAMES = {e["name"].lower() for e in FILES}
ARCH = drivers_prepare.machine_arch()[0]
VERSION = re.compile(r"epsonscan2[-_](?:bundle-)?(\d+(?:\.\d+)+)")
MAGIC = (b"\x1f\x8b", b"!<arch>\n")  # gzip (bundle, source), ar (a single deb)
LOG_LINES = 20
LICENCE = "plugin-licence-accepted"
RETRY = "retry-preparation"  # its content changes per request; prep remembers the last one
STALL_SECONDS = 30  # the watcher looks every 2 s
PREPARING_SECONDS = 300  # a run whose log stays silent longer was cut off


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


def last_change() -> float:
    """When the uploads folder last changed (a file added, removed or rewritten)."""
    files = files_dir()
    return (
        max((p.stat().st_mtime for p in (files, *files.iterdir())), default=0.0)
        if files.is_dir()
        else 0.0
    )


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
    """What the drivers watcher last did: absent | prepared | failed; `pending` while the files,
    the licence choice or a retry request changed since (the watcher prepares within seconds),
    `stalled` when such a change sits unhandled for long: the drivers service is not running."""
    out = Settings.from_env().drivers / "epsonscan2"
    try:
        manifest = json.loads((out / "manifest.json").read_text())
    except OSError, ValueError:
        manifest = {}
    state = manifest.get("status") if manifest.get("status") in ("prepared", "failed") else "absent"
    pending = (
        manifest.get("inputs", []) != accepted_files()
        or bool(manifest.get("licence")) != licence_accepted()
        or manifest.get("retry") != retry_token()
    )
    # the watcher rewrites its log from the start of a run, and a build keeps writing to it
    try:
        log_at = (out / "prepare.log").stat().st_mtime
    except OSError:
        log_at = 0.0
    changed, clock = last_change(), time.time()
    preparing = pending and log_at >= changed and clock - log_at < PREPARING_SECONDS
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
        "unused": manifest.get("unused", []),  # files of another release
        "pending": pending,
        "stalled": pending and not preparing and clock - changed > STALL_SECONDS,
        "kept": manifest.get("kept"),  # after a failure: the version still in use
    }


class DriverFile(BaseModel):
    sha256: str
    name: str
    version: str
    arch: str
    kind: str


class Release(BaseModel):
    version: str
    devices: int  # how many USB devices it supports
    models: list[str]  # those of them in the hand-kept model table


class Connected(BaseModel):
    """An Epson scanner on USB now or added in Settings, and the releases that support it:
    [] none ImmaScan knows, None cannot tell (a network name not in the model table)."""

    name: str
    usb: str | None
    releases: list[str] | None


class Brand(BaseModel):
    """A scanner brand with its own driver: supported (files on the allowlist) or planned."""

    id: str
    name: str
    driver: str
    site: str  # its official driver download site
    status: Literal["supported", "planned"]


class DriversOut(BaseModel):
    allowlist: list[dict[str, Any]]
    files: list[DriverFile]
    licence_accepted: bool
    status: dict[str, Any]
    network: list[str]
    arch: str  # this machine's, which the files must be for
    releases: list[Release]
    scanners: list[Connected]
    brands: list[Brand]


class UploadItem(BaseModel):
    name: str | None
    result: Literal["accepted", "duplicate", "rejected"] | None = None
    reason: str | None = None  # why it was rejected: a `driver_*` code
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


def model_key(name: str) -> str:
    """The model table's key: "EPSON L3350 Series" (eSCL) and "L3350 Series" (USB) give L3350."""
    return re.sub(r"\bEPSON\b|\bSERIES\b|\s", "", name.upper())


def newest_first(versions: list[str]) -> list[str]:
    return sorted(versions, key=drivers_prepare.release, reverse=True)


def connected(db: Db) -> list[Connected]:
    """Epson devices on USB (sysfs: no driver or device access needed, so it works before the
    driver is prepared) and the Epson scanners added in Settings, once per model."""
    seen: dict[str, tuple[str, str | None]] = {}
    for _, pid, name in sane.usb_devices("04b8"):
        usb = f"04b8:{pid}"
        seen.setdefault(model_key(name) or usb, (name or usb, usb))
    for caps, device in db.execute(select(ScannerPath.capabilities, ScannerPath.sane_device)):
        name = (caps or {}).get("make_model") or ""
        key = model_key(name)
        epson = "EPSON" in name.upper() or (device or "").startswith("epsonscan2:")
        if key and key not in seen and (epson or key in MODELS):
            seen[key] = (name, MODELS[key]["usb"] if key in MODELS else None)
    return [
        Connected(name=name, usb=usb, releases=None if usb is None else
                  newest_first([v for v, ids in RELEASES.items() if usb in ids]))
        for name, usb in seen.values()
    ]  # fmt: skip


@router.get("")
def get_drivers(db: Db) -> DriversOut:
    return DriversOut(
        allowlist=FILES,
        files=[file_out(s) for s in accepted_files()],
        licence_accepted=licence_accepted(),
        status=status(),
        network=network_ips(),
        arch=ARCH,
        releases=[
            Release(
                version=v,
                devices=len(RELEASES[v]),
                models=[m for m, e in MODELS.items() if e["usb"] in RELEASES[v]],
            )
            for v in newest_first(list(RELEASES))
        ],
        scanners=connected(db),
        brands=[Brand(id=k, **b) for k, b in BRANDS.items()],  # type: ignore[arg-type]
    )


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def why(name: str | None) -> str:
    """Why a file not on the allowlist was refused, guessed from its name so the page can say
    what to get instead. Acceptance never depends on the name, only on the hash."""
    n = re.sub(r" \(\d+\)", "", (name or "").lower())  # a browser's "file (1).tar.gz"
    if n in NAMES:
        return "driver_damaged"  # a known file name with other content: a broken download
    if n == "install.sh" or (n.startswith("epsonscan2") and n.endswith(".tar")):
        return "driver_unpacked"  # Windows' Explorer opens a .tar.gz like a folder
    if not n.startswith("epsonscan2"):
        return "driver_unknown_file"
    if not n.endswith((".x86_64.deb.tar.gz", ".src.tar.gz", "_amd64.deb")):
        return "driver_wrong_package"  # e.g. the .rpm bundle
    m = VERSION.match(n)
    return "driver_wrong_package" if m and m[1] in RELEASES else "driver_unknown_version"


def keep(uploads: list[Upload]) -> UploadOut:
    """Hash each upload; an allowlisted one for this machine moves to files/<sha256>, anything
    else is deleted with the reason."""
    files = files_dir()
    files.mkdir(parents=True, exist_ok=True)
    items = []
    for up in uploads:
        name = clean_name(up.name)
        item = UploadItem(name=name, error=up.error)
        if up.error in ("unsupported_file_type", "file_too_large"):  # no driver file at all
            item.error, item.result, item.reason = None, "rejected", why(name)
        elif not up.error:
            sha = sha256(up.path)
            entry = BY_SHA.get(sha)
            if entry is None or entry["size"] != up.size:
                item.result, item.reason = "rejected", why(name)
            elif entry["arch"] != ARCH:
                item.result, item.reason, item.file = "rejected", "driver_wrong_arch", file_out(sha)
            elif (files / sha).exists():
                item.result, item.file = "duplicate", file_out(sha)
            else:
                up.path.replace(files / sha)
                item.result, item.file = "accepted", file_out(sha)
        up.path.unlink(missing_ok=True)
        items.append(item)
    if any(i.result == "accepted" for i in items):  # the same name as a removed, broken file
        (files / RETRY).write_text(now())  # is new content: prepare again even after a failure
    return UploadOut(items=items)


@router.post("/files")
async def upload_files(request: Request) -> UploadOut:
    incoming = root() / "incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    limit = max(e["size"] for e in FILES)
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
    (a source build takes long); the watcher sees the new token and runs it again."""
    files_dir().mkdir(parents=True, exist_ok=True)
    (files_dir() / RETRY).write_text(now())
