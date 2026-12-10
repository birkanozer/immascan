"""SANE through the `scanimage` program (GPL: subprocess only, argument lists only)."""

import functools
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from immascan_api.config import Settings
from immascan_api.escl import STANDARD_DPI
from immascan_api.jobs import JobError

STOCK = Path("/etc/sane.d")
MODES = {"color": "Color", "gray": "Gray", "lineart": "Lineart"}
LIST_SECONDS = 30
EXT = ".tif"
SKIP = {"airscan", "escl"}  # eSCL goes through escl.py


@functools.cache
def _conf(conf: Path, stock: Path) -> None:
    """Write the private config dir once per process (concurrent calls would race on it): the
    stock backends minus airscan/escl, because eSCL scanners go through escl.py (the user adds
    those by URL; discovery would list them twice)."""
    (conf / "dll.d").mkdir(parents=True, exist_ok=True)
    lines = []
    if (stock / "dll.conf").is_file():
        for line in (stock / "dll.conf").read_text().splitlines():
            if (name := line.strip()) and not name.startswith("#") and name not in SKIP:
                lines.append(name)
    (conf / "dll.conf").write_text("\n".join(lines) + "\n")
    # an empty dll.d would hide the stock one (hplip, ...), so copy it minus airscan
    for f in (conf / "dll.d").iterdir():
        f.unlink(missing_ok=True)
    for f in (stock / "dll.d").glob("*") if (stock / "dll.d").is_dir() else []:
        if f.name not in SKIP and f.is_file():
            shutil.copy(f, conf / "dll.d" / f.name)


def _env() -> dict[str, str]:
    """The trailing colon keeps the stock dir on the search path for the backends' own .conf."""
    conf = Settings.from_env().data / "sane"
    _conf(conf, STOCK)
    return os.environ | {"SANE_CONFIG_DIR": f"{conf}:", "LC_ALL": "C"}


def _run(args: list[str], timeout: float, **kw: Any) -> subprocess.CompletedProcess[Any]:
    try:
        return subprocess.run(["scanimage", *args], env=_env(), timeout=timeout, check=False, **kw)
    except (OSError, subprocess.TimeoutExpired) as e:  # no scanimage, or a hung backend
        raise JobError("scanner_unreachable") from e


def list_devices() -> list[tuple[str, str]] | None:
    """(device name, display name) of every scanner SANE sees; None when the listing failed
    (no scanimage, timeout, error), which is not the same as "nothing plugged in"."""
    try:
        r = _run(["-L", "-f", "%d|%v %m%n"], LIST_SECONDS, capture_output=True, text=True)
    except JobError:
        return None
    if r.returncode != 0:
        return None
    out = []
    for line in r.stdout.splitlines():
        dev, sep, name = line.partition("|")
        if sep and dev.strip():  # "No scanners were identified" has no |
            out.append((dev.strip(), name.strip() or dev.strip()))
    return out


def _dpi(spec: str) -> list[int]:
    if "|" in spec:
        return [int(float(x)) for x in spec.split("|") if re.fullmatch(r"[\d.]+", x)]
    if m := re.fullmatch(r"(\d+)(?:\.\d+)?\.\.(\d+)(?:\.\d+)?", spec):
        lo, hi = int(m[1]), int(m[2])
        return [d for d in STANDARD_DPI if lo <= d <= hi]
    return []


def options(device: str) -> dict[str, Any]:
    """Normalised options from `scanimage -A`: resolutions, modes and the maximum area in mm."""
    r = _run([f"--device-name={device}", "-A"], LIST_SECONDS, capture_output=True, text=True)
    if r.returncode != 0:
        raise JobError("scanner_unreachable")
    res: list[int] = []
    modes: list[str] = []
    area: dict[str, float] = {}
    for line in r.stdout.splitlines():
        if m := re.match(
            r"\s+--resolution (\S+?)(?:dpi)?(?: \(in steps of \d+\))?(?: \[.*\])?$", line
        ):
            res = _dpi(m[1])
        elif m := re.match(r"\s+--mode (\S+)", line):
            names = {v.lower(): k for k, v in MODES.items()}
            modes = [names[x.lower()] for x in m[1].split("|") if x.lower() in names]
        elif m := re.match(r"\s+-([xy]) [\d.]+\.\.([\d.]+)mm", line):
            area["width" if m[1] == "x" else "height"] = float(m[2])
    if not (res and modes and len(area) == 2):
        raise JobError("scanner_unsupported")
    return {
        "resolutions": res,
        "modes": modes,
        "max_area_mm": area,
        "formats": ["image/tiff"],
    }


def scan(device: str, dpi: int, mode: str, out_path: Path) -> Path:
    """Scan the full geometry to TIFF. `out_path` is the target without extension."""
    area = options(device)["max_area_mm"]
    path = out_path.with_suffix(EXT)
    tmp = out_path.with_suffix(".part")  # a killed worker must not leave a file with the final name
    args = [
        f"--device-name={device}",
        f"--resolution={dpi}",
        f"--mode={MODES[mode]}",
        "-l", "0", "-t", "0",
        "-x", str(area["width"]), "-y", str(area["height"]),
        "--format=tiff",
    ]  # fmt: skip
    try:
        with tmp.open("wb") as f:
            r = _run(args, 300 + dpi, stdout=f, stderr=subprocess.DEVNULL)
        if r.returncode != 0 or tmp.stat().st_size == 0:
            raise JobError("scan_failed")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return path
