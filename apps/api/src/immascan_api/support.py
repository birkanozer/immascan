"""What this install can do (`GET /api/platform`) and the static support matrix, which the
README repeats. Values: yes, no, planned (not built yet), pending (needs verification)."""

import glob
import os
import platform
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select

from immascan_api import drivers, jobs, sane
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db
from immascan_api.models import ScannerPath

router = APIRouter(tags=["platform"], dependencies=[Depends(require_session)])
SYS_NET = Path("/sys/class/net")
USB_BUS = Path("/dev/bus/usb")
SANE_LIBS = "/usr/lib/*/sane/libsane-*.so.1"

PLATFORMS = ("linux_amd64", "linux_arm64", "macos_docker", "windows_docker")
FEATURES = (  # id, support per platform in PLATFORMS order
    ("import", ("yes", "yes", "yes", "yes")),
    ("escl_url", ("yes", "yes", "yes", "yes")),
    ("escl_mdns", ("planned", "planned", "no", "no")),
    ("usb_sane", ("yes", "yes", "no", "no")),
    ("epsonscan2", ("yes", "pending", "no", "no")),
    ("model_runners", ("yes", "yes", "yes", "yes")),
)
# Notes from the Epson L3350 probe (reports/20261210_0112_l3350-probe/report.md)
NOTES = ("escl_l3350", "usb_l3350", "epsonscan2_l3350", "epsonscan2_arm64")


def matrix() -> dict[str, Any]:
    return {
        "platforms": PLATFORMS,
        "features": [
            {"id": f, "support": dict(zip(PLATFORMS, v, strict=True))} for f, v in FEATURES
        ],
        "notes": NOTES,
    }


def mdns_possible() -> bool:
    """Heuristic: multicast discovery needs the host's network. Physical interfaces (they have a
    `device` link in sysfs, unlike veth/bridges) only show up with host networking or bare metal."""
    try:
        return any(
            (i / "device").exists() and (i / "operstate").read_text().strip() in ("up", "unknown")
            for i in SYS_NET.iterdir()
        )
    except OSError:
        return False


def sane_backends() -> list[str]:
    names = {  # exists() skips the Epson Scan 2 link while no driver is prepared
        Path(p).name.removeprefix("libsane-").removesuffix(".so.1")
        for p in glob.glob(SANE_LIBS)
        if os.path.exists(p)
    }
    return sorted(names - sane.SKIP)  # the ones ImmaScan itself switches off are not "available"


@router.get("/api/platform")
def get_platform(db: Db) -> dict[str, Any]:
    return {
        "arch": platform.machine(),
        "version": Settings.from_env().version,
        "sane_backends": sane_backends(),
        "usb_bus": USB_BUS.is_dir() and os.access(USB_BUS, os.R_OK | os.X_OK),
        "mdns": mdns_possible(),
        "scanners": {
            "sane": len(sane.list_devices() or []),
            "escl": db.scalar(select(func.count()).where(ScannerPath.kind == "escl_manual")),
        },
        "epsonscan2": drivers.status(),
        "worker": jobs.worker_state(),
        "matrix": matrix(),
    }
