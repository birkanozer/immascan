"""SANE through the `scanimage` program (GPL: subprocess only, argument lists only)."""

import fcntl
import functools
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from immascan_api.config import Settings
from immascan_api.escl import STANDARD_DPI
from immascan_api.jobs import JobError

STOCK = Path("/etc/sane.d")
MODES = {"color": "Color", "gray": "Gray", "lineart": "Lineart"}
ALIASES = {"grayscale": "gray", "monochrome": "lineart"}  # Epson Scan 2's names
SYS_USB = Path("/sys/bus/usb/devices")
RESET_SECONDS = 3
USBDEVFS_RESET = 0x5514
# shortcut: Epson Scan 2's USB stall, as the native tool and SANE's I/O status word it; the exact
# SANE text of a real stall was not captured, widen this if one slips through
STALL = (b"Unable to send data", b"Error during device I/O")
# The device refused to start: Epson Scan 2 says this for any empty first page, also on the
# flatbed when a paper or ink warning waits on its panel. Not a reason to try another way.
NOT_READY = (b"Document feeder out of documents",)


class Stall(JobError):
    """A failed scan whose error output names the known Epson USB stall."""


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
    """The trailing colon keeps the stock dir on the search path for the backends' own .conf.
    HOME is writable for Epson Scan 2, which reads its network scanner list from there."""
    data = Settings.from_env().data
    conf = data / "sane"
    _conf(conf, STOCK)
    home = data / "drivers" / "home"
    home.mkdir(parents=True, exist_ok=True)
    return os.environ | {"SANE_CONFIG_DIR": f"{conf}:", "LC_ALL": "C", "HOME": str(home)}


def _run(
    args: list[str], timeout: float, *, on_timeout: str = "scanner_unreachable", **kw: Any
) -> subprocess.CompletedProcess[Any]:
    try:
        return subprocess.run(["scanimage", *args], env=_env(), timeout=timeout, check=False, **kw)
    except OSError as e:  # no scanimage
        raise JobError("scanner_unreachable") from e
    except subprocess.TimeoutExpired as e:
        raise JobError(on_timeout) from e


def serial_from_device(device: str) -> str | None:
    """Serial inside an Epson Scan 2 device name (`epsonscan2:<model>:<serial>:esci2:...`)."""
    if not device.startswith("epsonscan2:"):
        return None
    head, sep, _ = device.partition(":esci2:")
    if not sep:
        return None
    _, colon, serial = head.removeprefix("epsonscan2:").rpartition(":")
    return serial.strip() or None if colon else None


def discover() -> list[tuple[str, str, str | None]] | None:
    """(device name, display name, serial) of every scanner SANE sees; None when the listing failed
    (no scanimage, timeout, error), which is not the same as "nothing plugged in"."""
    try:
        # -f alone: with -L, scanimage ignores the format
        r = _run(["-f", "%d|%v %m%n"], LIST_SECONDS, capture_output=True, text=True)
        # Epson Scan 2 lists a configured network scanner even without the plugin that scans it
        netif = Settings.from_env().drivers / "epsonscan2/lib/non-free-exec/es2netif"
    except JobError:
        return None
    if r.returncode != 0:
        return None
    out: list[tuple[str, str, str | None]] = []
    for line in r.stdout.splitlines():
        dev, sep, name = line.partition("|")
        dev = dev.strip()
        if sep and dev:  # "No scanners were identified" has no |
            serial: str | None = None
            if dev.startswith("epsonscan2:"):  # its model name ends in ":<serial>"
                if ":network:" in dev and not netif.exists():
                    continue
                head, colon, tail = name.rpartition(":")
                if colon:
                    name = head
                    serial = tail.strip() or None
                if serial is None:
                    serial = serial_from_device(dev)
            out.append((dev, name.strip() or dev, serial))
    return out


def list_devices() -> list[tuple[str, str]] | None:
    """(device name, display name) of every scanner SANE sees; None when the listing failed
    (no scanimage, timeout, error), which is not the same as "nothing plugged in"."""
    found = discover()
    return None if found is None else [(d, m) for d, m, _ in found]


def _dpi(spec: str) -> list[int]:
    if "|" in spec:
        return [int(float(x)) for x in spec.split("|") if re.fullmatch(r"[\d.]+", x)]
    if m := re.fullmatch(r"(\d+)(?:\.\d+)?\.\.(\d+)(?:\.\d+)?", spec):
        lo, hi = int(m[1]), int(m[2])
        return [d for d in STANDARD_DPI if lo <= d <= hi]
    return []


def _open_error(device: str, stderr: str | bytes) -> JobError:
    if "Device busy" in (stderr if isinstance(stderr, str) else stderr.decode(errors="replace")):
        return JobError("scanner_busy")  # in use: not a reason to try another way
    listing = list_devices()
    if listing is not None and device not in dict(listing):
        return JobError("scanner_device_missing")
    return JobError("scanner_unreachable")


def _parse(device: str) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """`scanimage -A` as (normalised options, our mode -> the device's mode name, extra scan
    arguments the device needs for a lossless page)."""
    r = _run([f"--device-name={device}", "-A"], LIST_SECONDS, capture_output=True, text=True)
    if r.returncode != 0:
        raise _open_error(device, r.stderr)
    res: list[int] = []
    names: dict[str, str] = {}
    area: dict[str, float] = {}
    extra: list[str] = []
    for line in r.stdout.splitlines():
        if m := re.match(
            r"\s+--resolution (\S+?)(?:dpi)?(?: \(in steps of \d+\))?(?: \[.*\])?$", line
        ):
            res = _dpi(m[1])
        elif m := re.match(r"\s+--mode (\S+)", line):
            ours = {v.lower(): k for k, v in MODES.items()} | ALIASES
            names = {ours[x.lower()]: x for x in m[1].split("|") if x.lower() in ours}
        elif m := re.match(r"\s+-([xy]) [\d.]+\.\.([\d.]+)mm", line):
            area["width" if m[1] == "x" else "height"] = float(m[2])
        elif line.lstrip().startswith("--transfer-format"):  # Epson Scan 2: yes means JPEG
            extra.append("--transfer-format=no")
    if not (res and names and len(area) == 2):
        raise JobError("scanner_unsupported")
    opts = {
        "resolutions": res,
        "modes": list(names),
        "max_area_mm": area,
        "formats": ["image/tiff"],
    }
    return opts, names, extra


def options(device: str) -> dict[str, Any]:
    """Normalised options from `scanimage -A`: resolutions, modes and the maximum area in mm."""
    return _parse(device)[0]


def usb_devices(vendor: str) -> list[tuple[Path, str, str]]:
    """(sysfs folder, product id, product name or "") of each USB device of `vendor` (lower-case
    hex). sysfs needs neither a driver nor access to the device nodes."""
    out = []
    for d in sorted(SYS_USB.glob("*")):
        try:
            if (d / "idVendor").read_text().strip() != vendor:
                continue
            pid = (d / "idProduct").read_text().strip()
        except OSError:
            continue
        try:
            name = (d / "product").read_text(errors="replace").strip()
        except OSError:
            name = ""
        out.append((d, pid, name))
    return out


def usb_reset(device: str) -> bool:
    """Reset the USB device behind an Epson Scan 2 device name (it ends in the decimal USB
    product id), the cure for its known stall ("Unable to send data"). Needs only write access
    to the device node, which the USB group gives."""
    product = device.rpartition(":")[2]
    if ":usb:" not in device or not product.isdigit():
        return False
    for d, pid, _ in usb_devices("04b8"):
        if pid != f"{int(product):04x}":
            continue
        try:
            bus, num = int((d / "busnum").read_text()), int((d / "devnum").read_text())
            fd = os.open(f"/dev/bus/usb/{bus:03d}/{num:03d}", os.O_WRONLY)
        except OSError:
            continue
        try:
            fcntl.ioctl(fd, USBDEVFS_RESET, 0)
            return True
        except OSError:
            return False
        finally:
            os.close(fd)
    return False


def scan(
    device: str,
    dpi: int,
    mode: str,
    out_path: Path,
    *,
    pick_dpi: Callable[[list[int]], int] | None = None,
    on_started: Callable[[], None] | None = None,
) -> Path:
    """Scan the full geometry to TIFF. `out_path` is the target without extension. An Epson
    Scan 2 USB device that stalls is reset and tried once more."""
    try:
        return _scan(device, dpi, mode, out_path, pick_dpi=pick_dpi, on_started=on_started)
    except Stall:
        if not (device.startswith("epsonscan2:") and usb_reset(device)):
            raise
        time.sleep(RESET_SECONDS)  # the device comes back on the bus
        try:
            return _scan(device, dpi, mode, out_path, pick_dpi=pick_dpi, on_started=on_started)
        except JobError as e:  # not back yet: it was reset mid-scan, so no other way either
            if str(e) in ("scanner_unreachable", "scanner_device_missing"):
                raise JobError("scan_failed") from e
            raise


def _scan(
    device: str,
    dpi: int,
    mode: str,
    out_path: Path,
    *,
    pick_dpi: Callable[[list[int]], int] | None = None,
    on_started: Callable[[], None] | None = None,
) -> Path:
    opts, names, extra = _parse(device)
    if pick_dpi is not None:
        dpi = pick_dpi(opts["resolutions"])
    area = opts["max_area_mm"]
    path = out_path.with_suffix(EXT)
    tmp = out_path.with_suffix(".part")  # a killed worker must not leave a file with the final name
    args = [
        f"--device-name={device}",
        f"--resolution={dpi}",
        f"--mode={names.get(mode, MODES[mode])}",
        "-l", "0", "-t", "0",
        "-x", str(area["width"]), "-y", str(area["height"]),
        "--format=tiff",
        *extra,
    ]  # fmt: skip
    if on_started is not None:
        on_started()
    try:
        with tmp.open("wb") as f:
            r = _run(args, 300 + dpi, on_timeout="scan_failed", stdout=f, stderr=subprocess.PIPE)
        if r.returncode != 0 or tmp.stat().st_size == 0:
            if b"open of device" in r.stderr:
                raise _open_error(device, r.stderr)
            if any(s in r.stderr for s in NOT_READY):
                raise JobError("scanner_not_ready")
            raise (Stall if any(s in r.stderr for s in STALL) else JobError)("scan_failed")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return path
