"""eSCL (AirScan) client, driven directly so JPEG quality can be set (sane-airscan cannot).

Sync httpx2: it runs in the worker process or a route thread. Errors are `JobError` codes. Never
log URLs here: they hold the device address.
"""

import contextlib
import ipaddress
import re
import socket
import ssl
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element  # type only; parsing goes through defusedxml

import defusedxml
import defusedxml.ElementTree as ET
import httpx2

from immascan_api.jobs import JobError

BUSY_SECONDS = 60  # a busy device answers 503 until its previous job is finished
MAX_CAPS_BYTES = 1_000_000
CAPS_SECONDS = 60  # the whole capabilities read, however slowly the device trickles
FINISH_SECONDS = 30
MAX_WIDTH, MAX_HEIGHT, MAX_DPI = 6000, 8400, 4800  # 1/300 in (~A3+); the device sets no limit
STANDARD_DPI = (75, 100, 150, 200, 300, 400, 600, 1200, 2400, 4800)
MODES = {"color": "RGB24", "gray": "Grayscale8", "lineart": "BlackAndWhite1"}
FORMAT_ORDER = ("image/png", "image/tiff", "image/jpeg")  # lossless first
EXT = {"image/png": ".png", "image/tiff": ".tif", "image/jpeg": ".jpg"}
_sleep = time.sleep  # tests replace it
# SSRF guard: a scanner lives on the LAN. No loopback, link-local (cloud metadata), unspecified,
# multicast or public address.
LAN = [
    ipaddress.ip_network(n)
    for n in (
        "10.0.0.0/8",  # leak-scan: allow
        "172.16.0.0/12",  # leak-scan: allow
        "192.168.0.0/16",  # leak-scan: allow
        "fc00::/7",
    )
]


def _resolve(host: str) -> list[str]:
    try:
        return [str(i[4][0]) for i in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]
    except OSError as e:
        raise JobError("scanner_unreachable") from e


def _where(u: httpx2.URL) -> tuple[str, str, int | None]:
    return u.scheme, u.host, u.port  # a default port is None on both sides


@dataclass(frozen=True)
class Device:
    """A scanner pinned to the address that passed the LAN check. Every request of one sequence
    connects to `base` (the IP), so DNS cannot change the target between check and use; the
    original name travels in the Host header and, for TLS, as SNI/certificate name."""

    base: str  # scheme://ip[:port]/prefix/eSCL
    origin: str  # scheme://ip[:port]
    host: str
    netloc: str

    def request(self, client: httpx2.Client, method: str, url: str, **kw: Any) -> httpx2.Request:
        """Only the pinned scheme, address and port may be requested, whatever built `url`."""
        want, got = httpx2.URL(self.origin), httpx2.URL(url)
        if _where(got) != _where(want):
            raise JobError("scanner_unsupported")
        kw["headers"] = {"Host": self.netloc} | kw.get("headers", {})
        return client.build_request(method, url, extensions={"sni_hostname": self.host}, **kw)


def pin(url: str) -> Device:
    """Resolve the host once; every address must be a LAN address (else `invalid_scanner_url`)."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    addrs = _resolve(host)
    for addr in addrs:
        ip = ipaddress.ip_address(addr.split("%")[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not any(ip in n for n in LAN):
            raise JobError("invalid_scanner_url")
    ip_host = addrs[0].split("%")[0]
    ip_host = f"[{ip_host}]" if ":" in ip_host else ip_host
    netloc = f"{ip_host}:{parts.port}" if parts.port else ip_host
    origin = f"{parts.scheme}://{netloc}"
    return Device(origin + parts.path, origin, host, parts.netloc.rpartition("@")[2])


JOB_ID = re.compile(r"/ScanJobs/([A-Za-z0-9._~-]+)/?")


def job_url(dev: Device, location: str) -> str:
    """The job URL from a device-supplied `Location`: only its path counts, and only if it is a
    plain path ending in /ScanJobs/<id>. It is rebuilt on the pinned origin, so whatever host the
    header names (devices put their own, often wrong, one there) is never contacted."""
    m = re.fullmatch(
        r"(?:https?://[A-Za-z0-9.:\[\]-]+)?(?P<path>/[A-Za-z0-9._~/-]*/ScanJobs/[A-Za-z0-9._~-]+/?)",
        location,
    )
    if m is None or "//" in m["path"] or ".." in m["path"]:
        raise JobError("scanner_unsupported")
    return str(httpx2.URL(dev.origin).copy_with(path=m["path"].rstrip("/")))


def scan_timeout(dpi: int) -> float:
    """Seconds one scan may take: the device holds the response while it scans (~8 min at 1200)."""
    return 120 + dpi * 0.6


def _code(e: httpx2.HTTPError) -> str:
    seen: BaseException | None = e
    while seen is not None:
        if isinstance(seen, ssl.SSLCertVerificationError):
            return "scanner_tls_untrusted"
        seen = seen.__cause__ or seen.__context__
    return "scan_failed" if isinstance(e, httpx2.ReadTimeout) else "scanner_unreachable"


def _send(client: httpx2.Client, dev: Device, method: str, url: str, **kw: Any) -> httpx2.Response:
    """Open a streamed response; 503 (busy) is retried with backoff. The caller closes it."""
    waited, delay = 0.0, 1.0
    while True:
        try:
            r = client.send(dev.request(client, method, url, **kw), stream=True)
        except httpx2.HTTPError as e:
            raise JobError(_code(e)) from e
        if r.status_code != 503:
            return r
        r.close()
        if waited >= BUSY_SECONDS:
            raise JobError("scanner_busy")
        _sleep(delay)
        waited, delay = waited + delay, min(delay * 2, 10)


def _client(verify: bool, timeout: float = 30) -> httpx2.Client:
    # per-device opt-in: `verify` is False only for a scanner the user accepted as self-signed
    return httpx2.Client(
        verify=verify, timeout=httpx2.Timeout(timeout, connect=10), follow_redirects=False
    )


def _text(el: Element, path: str) -> str | None:
    found = el.find(path)
    return found.text.strip() if found is not None and found.text else None


def capabilities(url: str, verify: bool) -> dict[str, Any]:
    """Platen capabilities of the device at `url` (ends in /eSCL), reduced to what we use."""
    return _capabilities(pin(url), verify)


def _capabilities(dev: Device, verify: bool) -> dict[str, Any]:
    with _client(verify) as client:
        r = _send(client, dev, "GET", f"{dev.base}/ScannerCapabilities")
        with contextlib.closing(r):
            if r.status_code != 200:
                raise JobError("scanner_unreachable")
            body = bytearray()
            deadline = time.monotonic() + CAPS_SECONDS
            try:  # never buffer more than the cap, nor wait longer than the deadline
                for chunk in _chunks(
                    r, deadline, MAX_CAPS_BYTES, "scanner_unsupported", "scanner_unreachable"
                ):
                    body += chunk
            except httpx2.HTTPError as e:
                raise JobError(_code(e)) from e
    try:
        root = ET.fromstring(body)
        platen = root.find("{*}Platen/{*}PlatenInputCaps")
        if platen is None:
            raise ValueError  # shortcut: flatbed only (photos), ADF-only devices are refused
        width, height = (
            int(_text(platen, "{*}MaxWidth") or 0),
            int(_text(platen, "{*}MaxHeight") or 0),
        )
        if width <= 0 or height <= 0:
            raise ValueError
        width, height = min(width, MAX_WIDTH), min(height, MAX_HEIGHT)
        res = [int(x.text or 0) for x in platen.findall(".//{*}DiscreteResolution/{*}XResolution")]
        if not res and (rng := platen.find(".//{*}XResolutionRange")) is not None:
            lo, hi = int(_text(rng, "{*}Min") or 0), int(_text(rng, "{*}Max") or 0)
            res = [d for d in STANDARD_DPI if lo <= d <= hi]
        comp = root.find("{*}CompressionFactorSupport")
        return {
            "make_model": _text(root, "{*}MakeAndModel") or "eSCL scanner",
            "width": width,  # 1/300 inch
            "height": height,
            "resolutions": sorted({d for d in res if 0 < d <= MAX_DPI}),
            "color_modes": [
                m.text for m in platen.findall(".//{*}ColorModes/{*}ColorMode") if m.text
            ],
            "formats": [
                m.text for m in platen.findall(".//{*}DocumentFormats/{*}DocumentFormat") if m.text
            ],
            "compression": (
                [int(_text(comp, "{*}Min") or 0), int(_text(comp, "{*}Max") or 0)]
                if comp is not None
                else None
            ),
            "intents": [
                i.text for i in platen.findall(".//{*}SupportedIntents/{*}Intent") if i.text
            ],
        }
    except (ET.ParseError, defusedxml.DefusedXmlException, ValueError) as e:
        raise JobError("scanner_unsupported") from e


def options(caps: dict[str, Any]) -> dict[str, Any]:
    """The stored capabilities as the normalised options the API serves."""
    return {
        "resolutions": caps["resolutions"],
        "modes": [k for k, v in MODES.items() if v in caps["color_modes"]],
        "max_area_mm": {
            "width": round(caps["width"] * 25.4 / 300, 1),
            "height": round(caps["height"] * 25.4 / 300, 1),
        },
        "formats": caps["formats"],
    }


def _settings_xml(caps: dict[str, Any], dpi: int, mode: str, fmt: str) -> bytes:
    extra = ""
    if "Photo" in caps["intents"]:
        extra += "<scan:Intent>Photo</scan:Intent>"
    if fmt == "image/jpeg" and caps["compression"]:  # factor 1 = best quality (L3350: q~92)
        extra += f"<scan:CompressionFactor>{caps['compression'][0]}</scan:CompressionFactor>"
    # element order as the device accepted it in the probe; the region is the whole platen
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<scan:ScanSettings xmlns:scan="http://schemas.hp.com/imaging/escl/2011/05/03"'
        ' xmlns:pwg="http://www.pwg.org/schemas/2010/12/sm"><pwg:Version>2.0</pwg:Version>'
        "<pwg:ScanRegions><pwg:ScanRegion>"
        "<pwg:ContentRegionUnits>escl:ThreeHundredthsOfInches</pwg:ContentRegionUnits>"
        f"<pwg:XOffset>0</pwg:XOffset><pwg:YOffset>0</pwg:YOffset>"
        f"<pwg:Width>{caps['width']}</pwg:Width><pwg:Height>{caps['height']}</pwg:Height>"
        "</pwg:ScanRegion></pwg:ScanRegions><pwg:InputSource>Platen</pwg:InputSource>"
        f"<scan:ColorMode>{MODES[mode]}</scan:ColorMode>"
        f"<scan:XResolution>{dpi}</scan:XResolution><scan:YResolution>{dpi}</scan:YResolution>"
        f"<pwg:DocumentFormat>{fmt}</pwg:DocumentFormat>{extra}</scan:ScanSettings>"
    ).encode()


def _finish(client: httpx2.Client, dev: Device, job: str) -> None:
    """Read NextDocument until the device says 404, then delete the job: a job left open keeps
    the scanner busy (503) for everyone."""
    with contextlib.suppress(httpx2.HTTPError):
        for _ in range(5):  # a platen job has one page; the rest is slack for a 503 or a stray page
            # streamed and closed unread: a stray page must not be buffered, and a hung device
            # must not hold the worker for the scan timeout
            r = client.send(
                dev.request(client, "GET", f"{job}/NextDocument", timeout=FINISH_SECONDS),
                stream=True,
            )
            r.close()
            if r.status_code == 404:
                break
            if r.status_code == 503:
                _sleep(1)
    with contextlib.suppress(httpx2.HTTPError):
        client.send(
            dev.request(client, "DELETE", job, timeout=FINISH_SECONDS)
        )  # 404 (already gone) is fine


def max_scan_bytes(caps: dict[str, Any], dpi: int) -> int:
    """Uncompressed 8-bit RGB over the whole platen at `dpi`, plus slack for headers."""
    px = -(-caps["width"] * dpi // 300) * -(-caps["height"] * dpi // 300)
    return int(px * 3 * 1.1) + 1024 * 1024


def _chunks(
    r: httpx2.Response,
    deadline: float,
    limit: int,
    too_large: str = "scan_too_large",
    late: str = "scan_failed",
) -> Iterator[bytes]:
    total = 0
    for chunk in r.iter_bytes(65536):
        total += len(chunk)
        if total > limit:
            raise JobError(too_large)
        if time.monotonic() > deadline:
            raise JobError(late)
        yield chunk


def scan(url: str, verify: bool, dpi: int, mode: str, out_path: Path) -> Path:
    """Scan the whole platen. `out_path` is the target without extension; the extension follows
    the format the device delivers. Bytes are stored exactly as received."""
    dev = pin(url)  # one resolution for the whole scan
    caps = _capabilities(dev, verify)
    fmt = next((f for f in FORMAT_ORDER if f in caps["formats"]), None)
    if fmt is None:
        raise JobError("scanner_unsupported")
    deadline = time.monotonic() + scan_timeout(dpi)
    tmp = out_path.with_suffix(".part")
    with _client(verify, scan_timeout(dpi)) as client:
        r = _send(
            client,
            dev,
            "POST",
            f"{dev.base}/ScanJobs",
            content=_settings_xml(caps, dpi, mode, fmt),
            headers={"Content-Type": "text/xml"},
        )
        with contextlib.closing(r):
            location = r.headers.get("Location", "")
            if r.status_code != 201:
                raise JobError("scan_failed")
        try:
            job = job_url(dev, location)
        except JobError:
            # shortcut: with no usable path the job cannot be named safely. If an id can be read,
            # finish it on the pinned base so the device is not left busy; else it times out.
            if m := JOB_ID.search(location):
                _finish(client, dev, f"{dev.base}/ScanJobs/{m[1]}")
            raise
        try:
            r = _send(client, dev, "GET", f"{job}/NextDocument")
            with contextlib.closing(r):
                if r.status_code != 200:
                    raise JobError("scan_failed")
                ctype = r.headers.get("Content-Type", fmt).split(";")[0].strip()
                with tmp.open("wb") as f:
                    for chunk in _chunks(r, deadline, max_scan_bytes(caps, dpi)):
                        f.write(chunk)
            path = out_path.with_suffix(EXT.get(ctype, EXT[fmt]))
            tmp.replace(path)
        except httpx2.HTTPError as e:
            raise JobError(_code(e)) from e
        except OSError as e:
            raise JobError("scan_failed") from e
        finally:
            tmp.unlink(missing_ok=True)
            _finish(client, dev, job)
    return path
