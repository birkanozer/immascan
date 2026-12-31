"""eSCL client, SANE driver, scanner registry and scan job, against a mocked eSCL device and a
fake `scanimage`. All data is synthetic; no real device address appears here."""

import io
import ssl
import stat
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from immascan_api import escl, jobs, mdns, outbound, sane, scanners, scans
from immascan_api.jobs import JobError
from immascan_api.models import Album, Job, JobStatus, Scan, ScannerPath
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

BASE = "https://scanner.test/eSCL"

CAPS = """<?xml version="1.0" encoding="UTF-8"?>
<scan:ScannerCapabilities xmlns:scan="http://schemas.hp.com/imaging/escl/2011/05/03"
 xmlns:pwg="http://www.pwg.org/schemas/2010/12/sm">
<pwg:Version>2.9</pwg:Version><pwg:MakeAndModel>Acme Test Series</pwg:MakeAndModel>
<scan:Platen><scan:PlatenInputCaps>
<scan:MaxWidth>2550</scan:MaxWidth><scan:MaxHeight>3510</scan:MaxHeight>
<scan:SettingProfiles><scan:SettingProfile>
<scan:ColorModes><scan:ColorMode>BlackAndWhite1</scan:ColorMode>
<scan:ColorMode>Grayscale8</scan:ColorMode><scan:ColorMode>RGB24</scan:ColorMode></scan:ColorModes>
<scan:DocumentFormats><pwg:DocumentFormat>application/pdf</pwg:DocumentFormat>
<pwg:DocumentFormat>image/jpeg</pwg:DocumentFormat></scan:DocumentFormats>
<scan:SupportedResolutions><scan:DiscreteResolutions>
<scan:DiscreteResolution><scan:XResolution>300</scan:XResolution><scan:YResolution>300</scan:YResolution></scan:DiscreteResolution>
<scan:DiscreteResolution><scan:XResolution>600</scan:XResolution><scan:YResolution>600</scan:YResolution></scan:DiscreteResolution>
</scan:DiscreteResolutions></scan:SupportedResolutions>
</scan:SettingProfile></scan:SettingProfiles>
<scan:SupportedIntents><scan:Intent>Document</scan:Intent><scan:Intent>Photo</scan:Intent></scan:SupportedIntents>
</scan:PlatenInputCaps></scan:Platen>
<scan:CompressionFactorSupport><scan:Min>1</scan:Min><scan:Max>3</scan:Max><scan:Normal>2</scan:Normal></scan:CompressionFactorSupport>
</scan:ScannerCapabilities>"""


def jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (200, 100, 50)).save(buf, "JPEG", quality=92)
    return buf.getvalue()


class Device:
    """A mocked eSCL device. `posts` are the ScanJobs answers in order (default: 201)."""

    def __init__(self, posts: list[int] | None = None, document: int = 200) -> None:
        self.posts = posts or [201]
        self.document = document
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[str] = []
        self.pages = 1  # NextDocument answers 200 this many times, then 404 (job finished)
        self.jpeg = jpeg_bytes()
        self.caps = CAPS
        self.location = "/eSCL/ScanJobs/7"

    def __call__(self, req: httpx2.Request) -> httpx2.Response:
        path = req.url.path.removeprefix("/eSCL")
        self.calls.append((req.method, path))
        if (req.method, path) == ("GET", "/ScannerCapabilities"):
            return httpx2.Response(200, content=self.caps)
        if (req.method, path) == ("POST", "/ScanJobs"):
            self.bodies.append(req.content.decode())
            status = self.posts.pop(0) if len(self.posts) > 1 else self.posts[0]
            return httpx2.Response(status, headers={"Location": self.location})
        if (req.method, path) == ("GET", "/ScanJobs/7/NextDocument"):
            if self.document != 200:
                return httpx2.Response(self.document)
            if self.pages > 0:
                self.pages -= 1
                return httpx2.Response(
                    200, headers={"Content-Type": "image/jpeg"}, content=self.jpeg
                )
            return httpx2.Response(404)
        if (req.method, path) == ("DELETE", "/ScanJobs/7"):
            return httpx2.Response(200)
        return httpx2.Response(500)


@pytest.fixture(autouse=True)
def lan_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """scanner.test resolves to a LAN address; tests never touch DNS."""
    monkeypatch.setattr(outbound, "_resolve", lambda host: ["192.168.1.50"])  # leak-scan: allow


@pytest.fixture(autouse=True)
def no_scanimage(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never reach the real SANE; `fake_scanimage` puts a stand-in on PATH."""
    monkeypatch.setenv("PATH", "/nonexistent")


@pytest.fixture
def mock_escl(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[..., Any]], list[bool]]:
    """Route every eSCL client to a handler; returns the `verify` values it was built with."""
    verifies: list[bool] = []

    def install(handler: Callable[..., Any]) -> list[bool]:
        def client(verify: bool, timeout: float = 30) -> httpx2.Client:
            verifies.append(verify)
            return httpx2.Client(transport=httpx2.MockTransport(handler), timeout=timeout)

        monkeypatch.setattr(escl, "_client", client)
        monkeypatch.setattr(escl, "_sleep", lambda s: None)
        return verifies

    return install


def test_capabilities_are_parsed(mock_escl: Any) -> None:
    mock_escl(Device())
    caps = escl.capabilities(BASE, True)
    assert caps == {
        "make_model": "Acme Test Series",
        "width": 2550,
        "height": 3510,
        "resolutions": [300, 600],
        "color_modes": ["BlackAndWhite1", "Grayscale8", "RGB24"],
        "formats": ["application/pdf", "image/jpeg"],
        "compression": [1, 3],
        "intents": ["Document", "Photo"],
    }
    assert escl.options(caps)["max_area_mm"] == {"width": 215.9, "height": 297.2}


@pytest.mark.parametrize(
    "body",
    [
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
        b"<scan:ScannerCapabilities xmlns:scan='urn:x'>&b;</scan:ScannerCapabilities>",
        b"not xml",
        b"<a xmlns:scan='urn:x'/>",  # no platen
    ],
)
def test_hostile_or_foreign_capabilities_are_unsupported(mock_escl: Any, body: bytes) -> None:
    mock_escl(lambda req: httpx2.Response(200, content=body))
    with pytest.raises(JobError, match="scanner_unsupported"):
        escl.capabilities(BASE, True)


def test_oversized_capabilities_are_refused_while_streaming(mock_escl: Any) -> None:
    class Endless(httpx2.SyncByteStream):
        sent = 0

        def __iter__(self) -> Any:
            while True:  # no Content-Length: only the running total can stop this
                Endless.sent += 65536
                yield b" " * 65536

    mock_escl(lambda req: httpx2.Response(200, stream=Endless()))
    with pytest.raises(JobError, match="scanner_unsupported"):
        escl.capabilities(BASE, True)
    assert Endless.sent <= escl.MAX_CAPS_BYTES + 2 * 65536
    mock_escl(lambda req: httpx2.Response(200, headers={"Content-Length": "9999999"}, content=b"x"))
    with pytest.raises(JobError, match="scanner_unsupported"):
        escl.capabilities(BASE, True)


def test_scan_larger_than_the_platen_could_hold_is_aborted(
    mock_escl: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dev = Device()
    mock_escl(dev)
    monkeypatch.setattr(escl, "max_scan_bytes", lambda caps, dpi: 100)
    with pytest.raises(JobError, match="scan_too_large"):
        escl.scan(BASE, True, 300, "color", tmp_path / "s")
    assert dev.calls[-1] == ("DELETE", "/ScanJobs/7") and list(tmp_path.iterdir()) == []


def test_scan_size_bound_is_uncompressed_rgb_plus_slack() -> None:
    # A4 at 300 dpi is ~27 MB uncompressed RGB; x1.1 + 1 MiB
    assert 29_000_000 < escl.max_scan_bytes({"width": 2550, "height": 3510}, 300) < 32_000_000


def test_scan_stores_bytes_as_received_and_finishes_the_job(mock_escl: Any, tmp_path: Path) -> None:
    dev = Device()
    verifies = mock_escl(dev)
    path = escl.scan(BASE, False, 300, "color", tmp_path / "s1")
    assert path.name == "s1.jpg"
    assert path.read_bytes() == dev.jpeg
    assert verifies == [False, False]  # the per-device flag reaches every client
    body = dev.bodies[0]
    assert "<pwg:Width>2550</pwg:Width><pwg:Height>3510</pwg:Height>" in body  # whole platen
    assert "<scan:Intent>Photo</scan:Intent>" in body
    assert "<scan:CompressionFactor>1</scan:CompressionFactor>" in body
    assert "<scan:ColorMode>RGB24</scan:ColorMode>" in body
    assert dev.calls[2:] == [
        ("GET", "/ScanJobs/7/NextDocument"),
        ("GET", "/ScanJobs/7/NextDocument"),  # 404: nothing left
        ("DELETE", "/ScanJobs/7"),
    ]
    assert not list(tmp_path.glob("*.part"))


def test_busy_scanner_is_retried_then_gives_up(mock_escl: Any, tmp_path: Path) -> None:
    dev = Device(posts=[503, 503, 201])
    mock_escl(dev)
    path = escl.scan(BASE, True, 300, "gray", tmp_path / "s")
    assert path.exists() and [c for c in dev.calls if c[0] == "POST"] == [("POST", "/ScanJobs")] * 3
    mock_escl(Device(posts=[503]))
    with pytest.raises(JobError, match="scanner_busy"):
        escl.scan(BASE, True, 300, "gray", tmp_path / "t")


def test_failed_document_still_finishes_the_job_and_leaves_no_file(
    mock_escl: Any, tmp_path: Path
) -> None:
    dev = Device(document=500)
    mock_escl(dev)
    with pytest.raises(JobError, match="scan_failed"):
        escl.scan(BASE, True, 300, "color", tmp_path / "s")
    assert dev.calls[-1] == ("DELETE", "/ScanJobs/7")
    assert ("GET", "/ScanJobs/7/NextDocument") in dev.calls
    assert list(tmp_path.iterdir()) == []


def test_untrusted_certificate_has_its_own_code(mock_escl: Any) -> None:
    def refuse(req: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("tls") from ssl.SSLCertVerificationError("self-signed")

    mock_escl(refuse)
    with pytest.raises(JobError, match="scanner_tls_untrusted"):
        escl.capabilities(BASE, True)

    def down(req: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down")

    mock_escl(down)
    with pytest.raises(JobError, match="scanner_unreachable"):
        escl.capabilities(BASE, True)


@pytest.mark.parametrize(
    "addrs",
    [
        ["127.0.0.1"],
        ["169.254.169.254"],
        ["0.0.0.0"],
        ["224.0.0.1"],
        ["8.8.8.8"],
        ["::1"],
        ["fe80::1%eth0"],
        ["::ffff:127.0.0.1"],
        ["192.168.1.5", "8.8.8.8"],  # one bad answer is enough  # leak-scan: allow
    ],
)
def test_only_lan_addresses_are_accepted(
    app_client: TestClient, mock_escl: Any, monkeypatch: pytest.MonkeyPatch, addrs: list[str]
) -> None:
    dev = Device()
    mock_escl(dev)
    monkeypatch.setattr(outbound, "_resolve", lambda host: addrs)
    r = add_escl(app_client)
    assert (r.status_code, r.json()["detail"]) == (422, "invalid_scanner_url")
    assert dev.calls == []  # nothing was sent


@pytest.mark.parametrize(
    "addrs",
    [["10.1.2.3"], ["172.16.9.9"], ["fd12::7"], ["::ffff:192.168.0.2"]],  # leak-scan: allow
)
def test_lan_addresses_pass(
    mock_escl: Any, monkeypatch: pytest.MonkeyPatch, addrs: list[str]
) -> None:
    mock_escl(Device())
    monkeypatch.setattr(outbound, "_resolve", lambda host: addrs)
    assert escl.capabilities(BASE, True)["make_model"] == "Acme Test Series"


def test_address_is_checked_again_before_each_scan(
    app_client: TestClient, mock_escl: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    dev = Device()
    mock_escl(dev)
    sid = add_escl(app_client).json()["id"]
    dev.calls.clear()
    monkeypatch.setattr(outbound, "_resolve", lambda host: ["169.254.169.254"])  # DNS changed
    with pytest.raises(JobError, match="invalid_scanner_url"):
        scans.scan_job({"scanner_id": sid, "dpi": 300, "mode": "color"})
    assert dev.calls == []


def test_dns_rebinding_between_check_and_request_cannot_redirect_the_scan(
    mock_escl: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The name resolves once; a second answer (169.254.169.254) is never asked for or used."""
    answers = iter([["192.168.1.50"], ["169.254.169.254"]] * 4)  # leak-scan: allow
    asked: list[str] = []

    def resolve(host: str) -> list[str]:
        asked.append(host)
        return next(answers)

    dev = Device()
    seen: list[tuple[str, str, Any]] = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        seen.append((req.url.host, req.headers["host"], req.extensions.get("sni_hostname")))
        return dev(req)

    mock_escl(handler)
    monkeypatch.setattr(outbound, "_resolve", resolve)
    escl.scan(BASE, True, 300, "color", tmp_path / "s")
    assert asked == ["scanner.test"] and len(seen) >= 5
    assert set(seen) == {("192.168.1.50", "scanner.test", "scanner.test")}  # leak-scan: allow


@pytest.mark.parametrize(
    ("location", "job_id"),
    [
        ("//evil/ScanJobs/1", "1"),
        ("@evil/ScanJobs/1", "1"),
        ("/eSCL/ScanJobs/1\r\nX:", "1"),
        ("/eSCL/../ScanJobs/1", "1"),
        ("eSCL/ScanJobs/1", "1"),
        ("//evil/x", None),
        ("", None),
    ],
)
def test_malformed_location_is_refused_and_the_job_is_still_finished_on_the_pinned_address(
    mock_escl: Any, tmp_path: Path, location: str, job_id: str | None
) -> None:
    dev = Device()
    dev.location = location
    hosts: set[str] = set()

    def handler(req: httpx2.Request) -> httpx2.Response:
        hosts.add(req.url.host)
        return dev(req)

    mock_escl(handler)
    with pytest.raises(JobError, match="scanner_unsupported"):
        escl.scan(BASE, True, 300, "color", tmp_path / "s")
    assert hosts == {"192.168.1.50"}  # leak-scan: allow
    deleted = [c for c in dev.calls if c[0] == "DELETE"]
    assert deleted == ([("DELETE", f"/ScanJobs/{job_id}")] if job_id else [])


@pytest.mark.parametrize(
    "location",
    [
        "/eSCL/ScanJobs/7",
        "/eSCL/ScanJobs/7/",
        "https://scanner.test/eSCL/ScanJobs/7",
        "https://scanner.test:443/eSCL/ScanJobs/7",
        "http://other-name.local:8080/eSCL/ScanJobs/7",  # only the path counts
    ],
)
def test_location_path_is_used_on_the_pinned_address_whatever_host_it_names(
    mock_escl: Any, tmp_path: Path, location: str
) -> None:
    dev = Device()
    dev.location = location
    hosts: set[str] = set()

    def handler(req: httpx2.Request) -> httpx2.Response:
        hosts.add(req.url.host)
        return dev(req)

    mock_escl(handler)
    assert escl.scan(BASE, True, 300, "color", tmp_path / "s").exists()
    assert hosts == {"192.168.1.50"}  # leak-scan: allow
    assert dev.calls[-1] == ("DELETE", "/ScanJobs/7")


def test_finishing_does_not_buffer_a_stray_page_and_has_its_own_timeout(mock_escl: Any) -> None:
    timeouts: list[Any] = []

    def handler(req: httpx2.Request) -> httpx2.Response:
        timeouts.append(req.extensions["timeout"])
        return httpx2.Response(200, content=b"x" * 5_000_000)  # a stray page, forever

    mock_escl(handler)
    d = escl.pin(BASE)
    with escl._client(True) as c:
        escl._finish(c, d, f"{d.origin}/eSCL/ScanJobs/7")
    assert len(timeouts) == 6  # 5 NextDocument + DELETE
    assert all(t["read"] == escl.FINISH_SECONDS for t in timeouts)


def test_device_limits_are_clamped(mock_escl: Any) -> None:
    huge = CAPS.replace("2550", "999999").replace("3510", "999999")
    huge = huge.replace(
        "<scan:XResolution>600</scan:XResolution>", "<scan:XResolution>99999</scan:XResolution>"
    )
    mock_escl(lambda req: httpx2.Response(200, content=huge))
    caps = escl.capabilities(BASE, True)
    assert (caps["width"], caps["height"]) == (escl.MAX_WIDTH, escl.MAX_HEIGHT)
    assert caps["resolutions"] == [300]


def test_capabilities_have_a_deadline_too(mock_escl: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    class Trickle(httpx2.SyncByteStream):
        def __iter__(self) -> Any:
            while True:
                yield b" "

    clock = iter(range(0, 10_000, 30))
    monkeypatch.setattr(time, "monotonic", lambda: next(clock))
    mock_escl(lambda req: httpx2.Response(200, stream=Trickle()))
    with pytest.raises(JobError, match="scanner_unreachable"):
        escl.capabilities(BASE, True)


def test_a_request_to_any_other_address_is_refused_before_it_is_sent() -> None:
    d = escl.pin(BASE)
    with httpx2.Client() as c, pytest.raises(JobError, match="scanner_unsupported"):
        d.request(c, "GET", "https://10.0.0.1/eSCL/x")  # leak-scan: allow


def test_redirects_are_never_followed() -> None:
    assert escl._client(True).follow_redirects is False


def test_unresolvable_host_is_just_unreachable(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def gone(host: str) -> list[str]:
        raise JobError("scanner_unreachable")

    monkeypatch.setattr(outbound, "_resolve", gone)
    r = add_escl(app_client)
    assert (r.status_code, r.json()["detail"]) == (502, "scanner_unreachable")


# SANE -----------------------------------------------------------------------------------------

OPTIONS = """All options specific to device `fake:usb:1':
  Scan Mode:
    --mode Lineart|Gray|Color [Color]
    --resolution 50..1200dpi (in steps of 1) [75]
  Geometry:
    -l 0..215.9mm [0]
    -t 0..297.18mm [0]
    -x 0..215.9mm [215.9]
    -y 0..297.18mm [297.18]
"""


@pytest.fixture
def fake_scanimage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "fake"
    d.mkdir()
    (d / "options.txt").write_text(OPTIONS)
    Image.new("RGB", (20, 10), "white").save(d / "scan.tif")
    exe = d / "scanimage"
    exe.write_text(
        f'#!/bin/sh\necho "$@" >> {d}/log\ncase "$*" in\n'
        f"-f*) printf 'fake:usb:1|Acme Flatbed 1\\n';;\n"
        f"*-A*) cat {d}/options.txt;;\n*) cat {d}/scan.tif;;\nesac\n"
    )
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{d}:/usr/bin:/bin")
    monkeypatch.setattr(sane, "STOCK", tmp_path / "stock")
    (tmp_path / "stock" / "dll.d").mkdir(parents=True)
    (tmp_path / "stock" / "dll.conf").write_text("# c\nnet\nairscan\nescl\npixma\n")
    (tmp_path / "stock" / "dll.d" / "airscan").write_text("airscan\n")
    (tmp_path / "stock" / "dll.d" / "hplip").write_text("hpaio\n")
    return d


def test_sane_lists_options_and_scans_with_argument_lists(
    fake_scanimage: Path, data_dir: Path, tmp_path: Path
) -> None:
    assert sane.list_devices() == [("fake:usb:1", "Acme Flatbed 1")]
    conf = (
        data_dir / "sane"
    )  # stock backends, minus airscan/escl, plus the stock dll.d minus airscan
    assert (conf / "dll.conf").read_text() == "net\npixma\n"
    assert [f.name for f in (conf / "dll.d").iterdir()] == ["hplip"]
    opts = sane.options("fake:usb:1")
    assert opts == {
        "resolutions": [75, 100, 150, 200, 300, 400, 600, 1200],
        "modes": ["lineart", "gray", "color"],
        "max_area_mm": {"width": 215.9, "height": 297.18},
        "formats": ["image/tiff"],
    }
    path = sane.scan("fake:usb:1", 600, "gray", tmp_path / "out")
    assert path.name == "out.tif" and not list(tmp_path.glob("*.part"))
    assert Image.open(path).size == (20, 10)
    last = (fake_scanimage / "log").read_text().splitlines()[-1]
    assert last == (
        "--device-name=fake:usb:1 --resolution=600 --mode=Gray -l 0 -t 0 -x 215.9 -y 297.18"
        " --format=tiff"
    )


# `scanimage -A` of an Epson L3350 through Epson Scan 2 (shortened; device name made up)
EPSON_OPTIONS = """All options specific to device `epsonscan2:L3350 Series:X:esci2:usb:ES02AC:5127':
    --mode Color|Grayscale|Monochrome [Monochrome]
    --source Flatbed|Flatbed [Flatbed]
    --resolution 50..1200dpi (in steps of 1) [200]
    -l 0..215.9mm [0]
    -t 0..297.18mm [0]
    -x 0..215.9mm [215.9]
    -y 0..297.18mm [297.18]
    --transfer-format[=(yes|no)] [yes]
        Selecting a compressed format such as JPEG(=yes) normally results in
"""
EPSON = "epsonscan2:L3350 Series:X:esci2:usb:ES02AC:5127"


def test_epsonscan2_modes_names_and_lossless_transfer(
    fake_scanimage: Path, data_dir: Path, tmp_path: Path
) -> None:
    (fake_scanimage / "options.txt").write_text(EPSON_OPTIONS)
    (fake_scanimage / "scanimage").write_text(
        (fake_scanimage / "scanimage")
        .read_text()
        .replace("fake:usb:1|Acme Flatbed 1", f"{EPSON}|EPSON L3350 Series:123456")
    )
    assert sane.list_devices() == [(EPSON, "EPSON L3350 Series")]  # no serial in the name
    net = "epsonscan2:networkscanner:esci2:network:192.168.1.70"  # leak-scan: allow
    (fake_scanimage / "scanimage").write_text(
        (fake_scanimage / "scanimage")
        .read_text()
        .replace("123456\\n", f"123456\\n{net}|EPSON network scanner\\n")
    )
    assert [d for d, _ in sane.list_devices()] == [EPSON]  # no plugin: Wi-Fi cannot scan
    netif = tmp_path / "volume/epsonscan2/lib/non-free-exec/es2netif"
    netif.parent.mkdir(parents=True)
    netif.touch()
    with pytest.MonkeyPatch.context() as m:
        m.setenv("IMMASCAN_DRIVERS", str(tmp_path / "volume"))
        assert [d for d, _ in sane.list_devices()] == [EPSON, net]
    assert sane.options(EPSON)["modes"] == ["color", "gray", "lineart"]
    sane.scan(EPSON, 600, "gray", tmp_path / "out")
    last = (fake_scanimage / "log").read_text().splitlines()[-1]
    assert "--mode=Grayscale" in last and last.endswith("--format=tiff --transfer-format=no")
    assert sane._env()["HOME"] == str(data_dir / "drivers" / "home")
    assert (data_dir / "drivers" / "home").is_dir()  # also for USB-only installs


@pytest.mark.parametrize(
    ("stderr", "device", "scans"),
    [
        ("scanimage: sane_start: Error during device I/O", EPSON, 2),
        ("Unable to send data", EPSON, 2),
        ("scanimage: sane_start: Document feeder jammed", EPSON, 1),  # not the stall
        ("scanimage: sane_start: Error during device I/O", "fake:usb:1", 1),  # not Epson Scan 2
    ],
)
def test_only_the_epson_usb_stall_is_reset_and_retried_once(
    fake_scanimage: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stderr: str,
    device: str,
    scans: int,
) -> None:
    (fake_scanimage / "options.txt").write_text(EPSON_OPTIONS)
    exe = fake_scanimage / "scanimage"
    exe.write_text(
        exe.read_text().replace(
            f"*) cat {fake_scanimage}/scan.tif;;", f"*) echo '{stderr}' >&2; exit 1;;"
        )
    )
    resets: list[str] = []
    monkeypatch.setattr(sane, "RESET_SECONDS", 0)
    monkeypatch.setattr(sane, "usb_reset", lambda d: resets.append(d) or True)
    with pytest.raises(JobError, match="scan_failed"):
        sane.scan(device, 600, "color", tmp_path / "out")
    log = (fake_scanimage / "log").read_text().splitlines()
    assert sum("--format=tiff" in line for line in log) == scans
    assert len(resets) == scans - 1


def test_out_of_documents_is_scanner_not_ready_without_retry(
    fake_scanimage: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An L3350 with a paper or ink warning on its panel answers this even on the flatbed."""
    (fake_scanimage / "options.txt").write_text(EPSON_OPTIONS)
    exe = fake_scanimage / "scanimage"
    exe.write_text(
        exe.read_text().replace(
            f"*) cat {fake_scanimage}/scan.tif;;",
            "*) echo 'scanimage: sane_start: Document feeder out of documents' >&2; exit 1;;",
        )
    )
    monkeypatch.setattr(sane, "usb_reset", lambda d: pytest.fail("no reset"))
    with pytest.raises(JobError, match="scanner_not_ready"):
        sane.scan(EPSON, 600, "color", tmp_path / "out")
    assert not list(tmp_path.glob("out*"))


def test_usb_reset_finds_the_epson_device_by_product_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name, vendor, product in (("1-1", "1d6b", "0002"), ("1-2", "04b8", "1407")):
        d = tmp_path / name
        d.mkdir()
        for f, v in (("idVendor", vendor), ("idProduct", product), ("busnum", "1"),
                     ("devnum", "20")):  # fmt: skip
            (d / f).write_text(v + "\n")
    monkeypatch.setattr(sane, "SYS_USB", tmp_path)
    opened: list[str] = []

    def fake_open(path: str, flags: int) -> int:
        opened.append(path)
        raise PermissionError(path)  # no USB group: the reset is skipped, not fatal

    monkeypatch.setattr(sane.os, "open", fake_open)
    assert sane.usb_reset(EPSON) is False
    assert opened == ["/dev/bus/usb/001/020"]
    assert sane.usb_reset("epsonscan2:networkscanner:esci2:network:x") is False


def test_sane_missing_program_means_the_listing_failed(
    monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    assert sane.list_devices() is None
    with pytest.raises(JobError, match="scanner_unreachable"):
        sane.options("x")


# API ------------------------------------------------------------------------------------------


def device_of(client: TestClient, pid: str) -> str | None:
    """A path's stored device name or URL (the API does not return them)."""
    with Session(client.app.state.engine) as s:  # type: ignore[attr-defined]
        p = s.get_one(ScannerPath, pid)
        return p.sane_device or p.url


def add_escl(client: TestClient, **kw: Any) -> Any:
    return client.post("/api/scanners", json={"url": BASE, **kw})


def test_discovered_lists_mdns_scanners_not_added_yet(
    app_client: TestClient, mock_escl: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_escl(Device())
    add_escl(app_client)
    other = "https://scanner2.test/eSCL"
    found = [
        ("http://192.168.7.60/eSCL", "Acme Test Series", "scanner.test"),  # leak-scan: allow
        ("https://scanner.test:8443/eSCL", "Acme Test Series", "x.local"),  # same host
        (other, "Acme Two", "scanner2.local"),
    ]
    monkeypatch.setattr(mdns, "discover", lambda: found)
    monkeypatch.setattr(mdns, "possible", lambda: False)
    assert app_client.get("/api/scanners/discovered").json() == []  # no host network: no query
    monkeypatch.setattr(mdns, "possible", lambda: True)
    assert app_client.get("/api/scanners/discovered").json() == [
        {"url": other, "model": "Acme Two"}
    ]


def test_registry_add_list_options_delete(app_client: TestClient, mock_escl: Any) -> None:
    mock_escl(Device())
    r = add_escl(app_client)
    assert r.status_code == 201 and r.json()["name"] == "Acme Test Series"
    sid = r.json()["id"]
    assert add_escl(app_client).status_code == 409  # same URL
    listed = app_client.get("/api/scanners").json()
    assert len(listed) == 1
    pid = listed[0]["paths"][0]["id"]
    assert listed == [
        {
            "id": sid,
            "kind": "escl_manual",
            "name": "Acme Test Series",
            "model": "Acme Test Series",
            "presets": {"dpi": None, "mode": None, "auto_colour": None},
            "paths": [{"id": pid, "kind": "escl_manual", "label": "escl", "preferred": True}],
        }
    ]
    opts = app_client.get(f"/api/scanners/{sid}/options").json()
    assert opts["resolutions"] == [300, 600] and opts["modes"] == ["color", "gray", "lineart"]
    assert app_client.delete(f"/api/scanners/{sid}").status_code == 204
    assert app_client.get(f"/api/scanners/{sid}/options").json()["detail"] == "scanner_not_found"


@pytest.mark.parametrize(
    "url",
    [
        "ftp://scanner.test",
        "scanner.test",
        "https://u:p@scanner.test",  # leak-scan: allow
        "https://h:99999x",
    ],
)
def test_registry_refuses_bad_urls(app_client: TestClient, url: str) -> None:
    r = app_client.post("/api/scanners", json={"url": url})
    assert (r.status_code, r.json()["detail"]) == (422, "invalid_scanner_url")


def test_registry_normalises_url_and_stores_tls_choice_only_on_opt_in(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    dev = Device()

    def selfsigned(verify: bool, timeout: float = 30) -> httpx2.Client:
        def handler(req: httpx2.Request) -> httpx2.Response:
            if verify:
                raise httpx2.ConnectError("tls") from ssl.SSLCertVerificationError("self-signed")
            seen.append(str(req.url))
            return dev(req)

        return httpx2.Client(transport=httpx2.MockTransport(handler))

    monkeypatch.setattr(escl, "_client", selfsigned)
    r = app_client.post("/api/scanners", json={"url": "https://scanner.test/?x=1"})
    assert (r.status_code, r.json()["detail"]) == (422, "scanner_tls_untrusted")
    assert app_client.get("/api/scanners").json() == []  # nothing stored
    r = app_client.post(
        "/api/scanners", json={"url": "https://scanner.test/", "allow_self_signed": True}
    )
    assert r.status_code == 201
    assert seen[0] == "https://192.168.1.50/eSCL/ScannerCapabilities"  # leak-scan: allow
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        row = s.scalar(select(ScannerPath).where(ScannerPath.scanner_id == r.json()["id"]))
        assert row is not None and row.tls_verify is False and row.url == BASE


def add_sane(client: TestClient, device: str = "fake:usb:1") -> Any:
    return client.post("/api/scanners", json={"sane_device": device})


def test_sane_devices_are_detected_and_added_only_on_request(
    app_client: TestClient, fake_scanimage: Path
) -> None:
    assert app_client.get("/api/scanners").json() == []  # nothing appears by itself
    found = app_client.get("/api/scanners/detected").json()
    assert found == [{"device": "fake:usb:1", "model": "Acme Flatbed 1"}]
    r = add_sane(app_client)
    assert r.status_code == 201
    assert (r.json()["kind"], r.json()["name"], r.json()["model"]) == (
        "sane",
        "Acme Flatbed 1",
        "Acme Flatbed 1",
    )
    assert app_client.get("/api/scanners/detected").json() == []  # added: not offered again
    assert add_sane(app_client).json()["detail"] == "scanner_exists"
    assert add_sane(app_client, "fake:usb:9").json()["detail"] == "scanner_not_detected"
    both = app_client.post("/api/scanners", json={"sane_device": "fake:usb:1", "url": BASE})
    assert (both.status_code, both.json()["detail"]) == (422, "invalid_scanner")
    assert app_client.post("/api/scanners", json={}).json()["detail"] == "invalid_scanner"
    (fake_scanimage / "scanimage").write_text("#!/bin/sh\n")  # unplugged: the row stays
    assert [s["id"] for s in app_client.get("/api/scanners").json()] == [r.json()["id"]]
    (fake_scanimage / "scanimage").write_text("#!/bin/sh\nexit 1\n")
    assert app_client.get("/api/scanners/detected").json()["detail"] == "scanner_unreachable"


def test_name_and_presets_are_the_users(app_client: TestClient, fake_scanimage: Path) -> None:
    sid = add_sane(app_client).json()["id"]
    url = f"/api/scanners/{sid}"
    presets = {"dpi": 1200, "mode": "gray", "auto_colour": True}
    r = app_client.patch(url, json={"name": "  Desk flatbed ", "presets": presets})
    assert r.status_code == 200 and r.json()["name"] == "Desk flatbed"
    assert r.json()["presets"] == presets and r.json()["model"] == "Acme Flatbed 1"
    assert app_client.patch(url, json={"name": "Desk"}).json()["presets"] == presets  # kept
    for bad in (
        {"name": " "},
        {"name": "x" * 81},
        {"presets": {"dpi": 10}},
        {"presets": {"mode": "infrared"}},
        {"presets": {"duplex": True}},
        {"kind": "escl_manual"},
    ):
        assert app_client.patch(url, json=bad).status_code == 422, bad
    assert app_client.patch("/api/scanners/nope", json={}).json()["detail"] == "scanner_not_found"
    named = app_client.post("/api/scanners", json={"sane_device": "fake:usb:1", "name": "A"})
    assert named.json()["detail"] == "scanner_exists"


def listing(fake: Path, *devices: str) -> None:
    """The fake lists these devices (all "Acme Flatbed 1"); any other call fails."""
    rows = "".join(f"{d}|Acme Flatbed 1\\n" for d in devices)
    (fake / "scanimage").write_text(
        f"#!/bin/sh\ncase \"$*\" in\n-f*) printf '{rows}';;\n*) exit 1;;\nesac\n"
    )


def test_replugged_usb_scanner_is_never_rebound_silently(
    app_client: TestClient, fake_scanimage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = add_sane(app_client).json()
    sid, pid = created["id"], created["paths"][0]["id"]
    url = f"/api/scanners/{sid}"
    listing(fake_scanimage, "fake:usb:2")  # replugged: a new device name
    before = app_client.get("/api/scanners").json()
    r = app_client.get(f"{url}/options")
    assert (r.status_code, r.json()["detail"]) == (409, "scanner_device_missing")
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)
    r = app_client.post("/api/scans", json={"scanner_id": sid, "dpi": 300, "mode": "color"})
    assert (r.status_code, r.json()["detail"]) == (409, "scanner_device_missing")
    assert app_client.get("/api/scanners").json() == before  # reads only
    # the user asks: one added row of the model missing, one unadded device of it listed
    assert app_client.post(f"{url}/paths/{pid}/rebind").status_code == 200
    assert device_of(app_client, pid) == "fake:usb:2"
    listing(fake_scanimage, "a", "b")  # two candidates: no guessing
    assert app_client.post(f"{url}/paths/{pid}/rebind").json()["detail"] == (
        "scanner_device_ambiguous"
    )
    listing(fake_scanimage, "fake:usb:2", "fake:usb:3")  # still listed: a passing failure
    assert app_client.post(f"{url}/paths/{pid}/rebind").json()["detail"] == (
        "scanner_device_ambiguous"
    )
    r = app_client.get(f"{url}/options")
    assert (r.status_code, r.json()["detail"]) == (502, "scanner_unreachable")
    # or the user picks the device by hand
    body = {"sane_device": "fake:usb:3"}
    assert app_client.post(f"{url}/paths/{pid}/rebind", json=body).status_code == 200
    assert device_of(app_client, pid) == "fake:usb:3"
    r = app_client.post(f"{url}/paths/{pid}/rebind", json={"sane_device": "zz"})
    assert r.json()["detail"] == "scanner_not_detected"


def test_rebind_needs_the_only_missing_row_of_its_model(
    app_client: TestClient, fake_scanimage: Path
) -> None:
    listing(fake_scanimage, "fake:usb:1", "fake:usb:2")
    one, two = (add_sane(app_client, d).json() for d in ("fake:usb:1", "fake:usb:2"))
    listing(fake_scanimage, "fake:usb:7")  # both twins gone, one new device: which is it?
    for sc in (one, two):
        r = app_client.post(f"/api/scanners/{sc['id']}/paths/{sc['paths'][0]['id']}/rebind")
        assert r.status_code == 409
    listing(fake_scanimage, "fake:usb:1", "fake:usb:7")  # only `two` is missing
    pid = two["paths"][0]["id"]
    assert app_client.post(f"/api/scanners/{two['id']}/paths/{pid}/rebind").status_code == 200
    assert device_of(app_client, pid) == "fake:usb:7"


def test_scan_job_end_to_end_with_mocked_device(
    app_client: TestClient, mock_escl: Any, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dev = Device()
    mock_escl(dev)
    sid = add_escl(app_client).json()["id"]
    # the dispatcher would run the handler in another process, where the mock does not exist
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)
    bad = app_client.post("/api/scans", json={"scanner_id": sid, "dpi": 1200, "mode": "color"})
    assert (bad.status_code, bad.json()["detail"]) == (422, "invalid_scan_options")
    r = app_client.post("/api/scans", json={"scanner_id": sid, "dpi": 300, "mode": "color"})
    assert r.status_code == 202 and r.json()["kind"] == "scan"
    payload = r.json()["payload"]
    assert payload == {
        "scanner_id": sid,
        "dpi": 300,
        "mode": "color",
        "auto_colour": None,
        "album_id": None,  # the Default album
        "export_format": None,  # follows the album
        "lossless": False,
        "scan_id": payload["scan_id"],  # minted with the job: the Scan page opens it when done
    }
    lost = {"scanner_id": sid, "dpi": 300, "mode": "color", "album_id": "nope"}
    assert app_client.post("/api/scans", json=lost).json()["detail"] == "album_not_found"
    album = app_client.post("/api/albums", json={"name": "A"}).json()["id"]
    r2 = app_client.post("/api/scans", json={**lost, "album_id": album})
    assert r2.json()["payload"]["album_id"] == album

    scans.scan_job(payload)
    scans.scan_job(payload)  # a re-run after the scan was saved adds nothing
    items = app_client.get("/api/scans").json()["items"]
    assert len(items) == 1
    scan = items[0]
    assert scan["id"] == payload["scan_id"]
    assert (scan["source"], scan["dpi"], scan["width"], scan["height"]) == ("scan", 300, 40, 30)
    assert (scan["bit_depth"], scan["status"]) == (8, "new")
    assert (scan["export_format"], scan["file_format"]) == (None, "jpeg")
    assert (scan["path_label"], scan["fallback_from"]) == ("escl", None)
    assert app_client.get(f"/api/scans/{scan['id']}").json() == scan
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        path = s.get_one(Scan, scan["id"]).path
    assert (data_dir / path).read_bytes() == dev.jpeg
    names = {p.name for p in (data_dir / "scans").iterdir()}
    assert names == {Path(path).name, f"{scan['id']}.preview.jpg"}  # the re-run left nothing
    assert app_client.get("/api/scans/nope").json()["detail"] == "scan_not_found"
    dev.pages = 1  # one more page for the second scan
    scans.scan_job(r2.json()["payload"])
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert s.get_one(Scan, r2.json()["payload"]["scan_id"]).album_id == album


def test_a_rerun_finishes_what_the_saved_scan_lacks(
    app_client: TestClient, mock_escl: Any, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run before died after saving the row: the re-run makes the missing preview and
    queues the split again unless one is waiting, running or done."""
    mock_escl(Device())
    sid = add_escl(app_client).json()["id"]
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)
    monkeypatch.setitem(jobs.HANDLERS, "scan_split", jobs.noop)
    payload = app_client.post(
        "/api/scans", json={"scanner_id": sid, "dpi": 300, "mode": "color"}
    ).json()["payload"]
    scans.scan_job(payload)
    engine = app_client.app.state.engine  # type: ignore[attr-defined]
    scan_id = payload["scan_id"]
    split = select(Job).where(Job.kind == "scan_split")

    def splits() -> list[str]:
        with Session(engine) as s:
            return [j.status for j in s.scalars(split)]

    with Session(engine) as s, s.begin():
        preview = scans.preview_path(data_dir / s.get_one(Scan, scan_id).path, scan_id)
        for j in s.scalars(split):
            j.status = "failed"  # as if it never ran
    preview.unlink()
    scans.scan_job(payload)
    assert preview.exists() and len(splits()) == 2
    scans.scan_job(payload)  # one is waiting (or done): no third
    assert len(splits()) == 2


def test_scan_job_failure_is_a_code_and_unknown_scanner_is_404(
    app_client: TestClient, mock_escl: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_escl(Device())
    sid = add_escl(app_client).json()["id"]
    r = app_client.post("/api/scans", json={"scanner_id": "nope", "dpi": 300, "mode": "color"})
    assert r.json()["detail"] == "scanner_not_found"
    mock_escl(Device(document=500))
    with pytest.raises(JobError, match="scan_failed"):
        scans.scan_job({"scanner_id": sid, "dpi": 300, "mode": "color"})
    assert app_client.get("/api/scans").json()["items"] == []


def test_scan_bigger_than_the_platen_is_not_kept(
    app_client: TestClient, mock_escl: Any, data_dir: Path
) -> None:
    dev = Device()
    dev.caps = CAPS.replace("2550", "10").replace("3510", "10")  # a 10x10 (1/300 in) platen
    big = io.BytesIO()
    Image.new("RGB", (1000, 1000), "white").save(big, "JPEG")  # small bytes, many pixels
    dev.jpeg = big.getvalue()
    mock_escl(dev)
    sid = add_escl(app_client).json()["id"]
    with pytest.raises(JobError, match="scan_failed"):
        scans.scan_job({"scanner_id": sid, "dpi": 300, "mode": "color"})
    assert app_client.get("/api/scans").json()["items"] == []
    assert list((data_dir / "scans").iterdir()) == []


def test_sane_scan_job_end_to_end(
    app_client: TestClient, fake_scanimage: Path, data_dir: Path
) -> None:
    sid = add_sane(app_client).json()["id"]
    scans.scan_job({"scanner_id": sid, "dpi": 300, "mode": "color"})
    scan = app_client.get("/api/scans").json()["items"][0]
    assert (scan["width"], scan["height"], scan["bit_depth"]) == (20, 10, 8)
    assert len(list((data_dir / "scans").glob("*.tif"))) == 1  # named per run, not by scan id


def test_scan_job_runs_through_the_dispatcher_and_fails_with_a_code(  # error is a code, job ends
    app_client: TestClient, mock_escl: Any
) -> None:
    mock_escl(Device())
    sid = add_escl(app_client).json()["id"]
    job = app_client.post("/api/scans", json={"scanner_id": sid, "dpi": 300, "mode": "color"})
    app_client.delete(f"/api/scanners/{sid}")  # the worker finds no scanner
    for _ in range(300):
        body = app_client.get(f"/api/jobs/{job.json()['id']}").json()
        if body["status"] == "failed":
            break
        time.sleep(0.05)
    assert body["error"] == "scanner_not_found"


def test_scan_runs_on_its_own_and_carries_the_colour_choice(
    app_client: TestClient, mock_escl: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Leaving the page (or logging out) does not touch a running scan: the job is a row the
    dispatcher works through, nothing polls it; and the Scan page's choice reaches the scan."""
    mock_escl(Device())
    sid = add_escl(app_client).json()["id"]
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)  # the real handler runs below, inline
    job = app_client.post(
        "/api/scans", json={"scanner_id": sid, "dpi": 300, "mode": "color", "auto_colour": True}
    ).json()
    assert app_client.post("/api/logout").status_code == 204  # the client is gone
    engine = app_client.app.state.engine  # type: ignore[attr-defined]
    for _ in range(800):
        with Session(engine) as s:
            if (row := s.get(Job, job["id"])) is not None and row.status == "done":
                break
        time.sleep(0.05)
    else:
        raise AssertionError("the scan job did not finish without a client")
    scans.scan_job(job["payload"])
    with Session(engine) as s:
        assert s.scalars(select(Scan.auto_colour)).one() is True


def test_scan_run_that_lost_its_job_keeps_nothing(
    app_client: TestClient, data_dir: Path, mock_escl: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run whose job was re-queued meanwhile (its dispatcher taken for dead) adds no scan and
    deletes what it scanned; the run that owns the job keeps its scan."""
    mock_escl(Device())
    sid = add_escl(app_client).json()["id"]
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        job = Job(kind="scan", payload={}, status="running", owner="api:now")
        s.add(job)
        s.flush()
        job_id = job.id
    payload = {
        "scanner_id": sid,
        "dpi": 300,
        "mode": "color",
        "scan_id": "01a00000-0000-7000-8000-000000000001",
    }
    with pytest.raises(JobError):
        scans.scan_job({**payload, "_job": [job_id, "api:before"]})
    assert app_client.get("/api/scans").json()["items"] == []
    assert list((data_dir / "scans").iterdir()) == []
    mock_escl(Device())
    scans.scan_job({**payload, "_job": [job_id, "api:now"]})
    assert len(app_client.get("/api/scans").json()["items"]) == 1
    kept = set((data_dir / "scans").iterdir())

    class Unsaved(Session):  # as if the owner committed after this run's "already saved" check
        def get(self, entity: Any, ident: Any, **kw: Any) -> Any:
            return None if entity is Scan else super().get(entity, ident, **kw)

    monkeypatch.setattr(scans, "Session", Unsaved)
    mock_escl(Device())
    with pytest.raises(JobError):  # lost, and the id is taken: it deletes only its own file
        scans.scan_job({**payload, "_job": [job_id, "api:before"]})
    assert set((data_dir / "scans").iterdir()) == kept


def test_auto_split_setting_defaults_on(app_client: TestClient) -> None:
    assert app_client.get("/api/settings/auto_split").json() == {"enabled": True}
    assert app_client.put("/api/settings/auto_split", json={"enabled": False}).status_code == 200
    assert app_client.get("/api/settings/auto_split").json() == {"enabled": False}
    assert app_client.put("/api/settings/auto_split", json={"enabled": "x"}).status_code == 422


# m21 scanner_paths ----------------------------------------------------------------------------


def _caps_with_serial(serial: str, model: str = "EPSON L3350 Series") -> str:
    return CAPS.replace(
        "<pwg:MakeAndModel>Acme Test Series</pwg:MakeAndModel>",
        f"<pwg:MakeAndModel>{model}</pwg:MakeAndModel>"
        f"<pwg:SerialNumber>{serial}</pwg:SerialNumber>",
    )


def _write_listing(fake: Path, lines: list[tuple[str, str]], options_ok: bool = True) -> None:
    rows = "".join(f"{d}|{m}\\n" for d, m in lines)
    opt = f"cat {fake}/options.txt" if options_ok else "exit 1"
    (fake / "scanimage").write_text(
        f'#!/bin/sh\ncase "$*" in\n'
        f"-f*) printf '{rows}';;\n"
        f"*-A*) {opt};;\n"
        f"*) cat {fake}/scan.tif;;\nesac\n"
    )


def test_rank_orders_all_four_path_kinds() -> None:
    usb = ScannerPath(
        id="p4",
        scanner_id="s",
        kind="sane",
        sane_device="epsonscan2:L3350 Series:X0TEST0001:esci2:usb:ES02AC:5127",
    )
    net = ScannerPath(
        id="p3",
        scanner_id="s",
        kind="sane",
        sane_device="epsonscan2:networkscanner:esci2:network:scanner.test",
    )
    other = ScannerPath(id="p2", scanner_id="s", kind="sane", sane_device="epson2:libusb:001:004")
    wifi = ScannerPath(id="p1", scanner_id="s", kind="escl_manual", url=BASE)
    ordered = sorted([wifi, other, net, usb], key=scanners.rank)
    assert [scanners.rank(p) for p in ordered] == [0, 1, 2, 3]
    assert [scanners.path_label(p) for p in ordered] == [
        "epsonscan2_usb",
        "epsonscan2_network",
        "sane",
        "escl",
    ]


def test_serial_read_from_epsonscan2_and_escl_and_never_exposed(
    app_client: TestClient, fake_scanimage: Path, mock_escl: Any
) -> None:
    usb = "epsonscan2:L3350 Series:X0TEST0001:esci2:usb:ES02AC:5127"
    _write_listing(fake_scanimage, [(usb, "EPSON L3350 Series:X0TEST0001")])
    # discover keeps serial internally; list_devices & /detected strip it from display name
    assert sane.discover() == [(usb, "EPSON L3350 Series", "X0TEST0001")]
    assert sane.list_devices() == [(usb, "EPSON L3350 Series")]
    found = app_client.get("/api/scanners/detected").json()
    assert found == [{"device": usb, "model": "EPSON L3350 Series"}]
    assert "X0TEST0001" not in found[0]["model"]
    # fallback to device name when model name omits :<serial>
    _write_listing(fake_scanimage, [(usb, "EPSON L3350 Series")])
    assert sane.discover() == [(usb, "EPSON L3350 Series", "X0TEST0001")]

    dev = Device()
    dev.caps = _caps_with_serial("X0TEST0002")
    mock_escl(dev)
    assert escl.capabilities(BASE, True)["serial"] == "X0TEST0002"
    r = add_escl(app_client)
    assert r.status_code == 201
    # serial is stored on the path and never leaked in API responses
    assert "X0TEST0002" not in r.text
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        path = s.scalar(select(ScannerPath).where(ScannerPath.scanner_id == r.json()["id"]))
        assert path is not None and path.serial == "X0TEST0002"


def test_attach_by_serial_both_directions_and_duplicate_is_409(
    app_client: TestClient, fake_scanimage: Path, mock_escl: Any
) -> None:
    """Adding a SANE device or eSCL URL whose serial matches an existing path attaches it to that
    scanner (201) in rank order; re-adding the exact same device or URL returns 409."""
    usb = "epsonscan2:L3350 Series:X0TEST0001:esci2:usb:ES02AC:5127"
    _write_listing(fake_scanimage, [(usb, "EPSON L3350 Series:X0TEST0001")])
    dev = Device()
    dev.caps = _caps_with_serial("X0TEST0001")
    mock_escl(dev)

    # eSCL first, then Epson Scan 2 USB attaches and becomes preferred
    r1 = add_escl(app_client, name="Study Scanner")
    assert r1.status_code == 201
    sid = r1.json()["id"]
    app_client.patch(f"/api/scanners/{sid}", json={"presets": {"dpi": 600, "mode": "color"}})

    r2 = add_sane(app_client, usb)
    assert r2.status_code == 201
    body = r2.json()
    assert body["id"] == sid
    assert body["name"] == "Study Scanner"
    assert body["presets"]["dpi"] == 600
    assert body["kind"] == "sane"
    assert [(p["label"], p["preferred"]) for p in body["paths"]] == [
        ("epsonscan2_usb", True),
        ("escl", False),
    ]
    assert not {"device"} & body.keys() and not {"sane_device", "url"} & body["paths"][0].keys()
    assert len(app_client.get("/api/scanners").json()) == 1
    # Exact duplicates still fail with 409 scanner_exists
    dup_sane = add_sane(app_client, usb)
    assert (dup_sane.status_code, dup_sane.json()["detail"]) == (409, "scanner_exists")
    dup_escl = add_escl(app_client)
    assert (dup_escl.status_code, dup_escl.json()["detail"]) == (409, "scanner_exists")

    # Reverse direction: USB first, then eSCL attaches behind it
    usb2 = "epsonscan2:L3350 Series:X0TEST0009:esci2:usb:ES02AC:5128"
    _write_listing(
        fake_scanimage,
        [(usb, "EPSON L3350 Series:X0TEST0001"), (usb2, "EPSON L3350 Series:X0TEST0009")],
    )
    dev2 = Device()
    dev2.caps = _caps_with_serial("X0TEST0009")
    mock_escl(dev2)
    r3 = add_sane(app_client, usb2)
    assert r3.status_code == 201
    r4 = app_client.post("/api/scanners", json={"url": "https://scanner-two.test/eSCL"})
    assert r4.status_code == 201 and r4.json()["id"] == r3.json()["id"]
    assert [p["label"] for p in r4.json()["paths"]] == ["epsonscan2_usb", "escl"]


def test_same_model_without_serial_stays_separate_and_manual_merge_keeps_choice(
    app_client: TestClient, fake_scanimage: Path, mock_escl: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Focus 2: two scanners of the same model without serials stay two scanners; manual
    merge moves paths, keeps the chosen name and presets, repoints references, deletes the other."""
    # the queued scan job below must stay queued: a dispatcher claim made the test flaky
    monkeypatch.setattr(jobs, "_claim", lambda *a, **k: None)
    _write_listing(fake_scanimage, [("fake:usb:1", "Acme Test Series")])
    mock_escl(Device())  # CAPS has no SerialNumber

    sane_r = app_client.post("/api/scanners", json={"sane_device": "fake:usb:1", "name": "USB One"})
    escl_r = app_client.post("/api/scanners", json={"url": BASE, "name": "Wi-Fi One"})
    assert sane_r.status_code == 201 and escl_r.status_code == 201
    sane_id, escl_id = sane_r.json()["id"], escl_r.json()["id"]
    assert sane_id != escl_id
    assert len(app_client.get("/api/scanners").json()) == 2

    app_client.patch(f"/api/scanners/{sane_id}", json={"presets": {"dpi": 600, "mode": "color"}})
    app_client.patch(f"/api/scanners/{escl_id}", json={"presets": {"dpi": 300, "mode": "gray"}})

    # Seed an album and a scan job referencing escl_id so merge must repoint them
    alb_id = app_client.post(
        "/api/albums", json={"name": "Box 1", "presets": {"scanner_id": escl_id}}
    ).json()["id"]
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        job = Job(kind="scan", payload={"scanner_id": escl_id, "dpi": 300}, status="queued")
        running = Job(kind="scan", payload={"scanner_id": escl_id, "dpi": 300}, status="running")
        s.add_all([job, running])
        s.flush()
        job_id, running_id = job.id, running.id

    # Self-merge and missing target are rejected
    assert (
        app_client.post(
            f"/api/scanners/{sane_id}/merge", json={"other": sane_id, "keep": "this"}
        ).status_code
        == 422
    )
    assert (
        app_client.post(
            f"/api/scanners/{sane_id}/merge", json={"other": "nope", "keep": "this"}
        ).status_code
        == 404
    )

    # Merge keeping "other"'s name and presets
    merged = app_client.post(
        f"/api/scanners/{sane_id}/merge", json={"other": escl_id, "keep": "other"}
    )
    assert merged.status_code == 200
    body = merged.json()
    assert body["id"] == sane_id
    assert body["name"] == "Wi-Fi One"
    assert body["presets"] == {"dpi": 300, "mode": "gray", "auto_colour": None}
    assert [(p["label"], p["preferred"]) for p in body["paths"]] == [
        ("sane", True),
        ("escl", False),
    ]
    assert len(app_client.get("/api/scanners").json()) == 1
    assert app_client.get(f"/api/scanners/{escl_id}/options").status_code == 404

    # Album preset and scan job payload now point at sane_id
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert s.get_one(Album, alb_id).presets["scanner_id"] == sane_id  # type: ignore[index]
        assert s.get_one(Job, job_id).payload["scanner_id"] == sane_id
        # a running job writes its own payload: the merge leaves it alone
        assert s.get_one(Job, running_id).payload["scanner_id"] == escl_id

    # Also test keep="this"
    third = app_client.post(
        "/api/scanners", json={"url": "https://scanner-third.test/eSCL", "name": "Third"}
    ).json()["id"]
    m2 = app_client.post(f"/api/scanners/{sane_id}/merge", json={"other": third, "keep": "this"})
    assert m2.status_code == 200
    assert m2.json()["name"] == "Wi-Fi One"
    assert len(m2.json()["paths"]) == 3


def test_delete_preferred_path_keeps_scanner_and_delete_last_removes_it(
    app_client: TestClient, fake_scanimage: Path, mock_escl: Any
) -> None:
    """Review Focus 5: removing the preferred path leaves the scanner with the remaining path
    promoted to preferred; removing the last path removes the scanner."""
    usb = "epsonscan2:L3350 Series:X0TEST0001:esci2:usb:ES02AC:5127"
    _write_listing(fake_scanimage, [(usb, "EPSON L3350 Series:X0TEST0001")])
    dev = Device()
    dev.caps = _caps_with_serial("X0TEST0001")
    mock_escl(dev)

    add_escl(app_client, name="My Epson")
    both = add_sane(app_client, usb).json()
    sid = both["id"]
    app_client.patch(f"/api/scanners/{sid}", json={"presets": {"dpi": 600}})
    usb_pid, escl_pid = both["paths"][0]["id"], both["paths"][1]["id"]
    assert both["paths"][0]["preferred"] is True

    # Unknown path id returns 404
    assert app_client.delete(f"/api/scanners/{sid}/paths/nope").status_code == 404

    # Remove the preferred USB path: scanner stays with presets and eSCL becomes preferred
    assert app_client.delete(f"/api/scanners/{sid}/paths/{usb_pid}").status_code == 204
    remaining = app_client.get("/api/scanners").json()
    assert len(remaining) == 1
    assert remaining[0]["id"] == sid and remaining[0]["name"] == "My Epson"
    assert remaining[0]["presets"]["dpi"] == 600
    assert remaining[0]["kind"] == "escl_manual"
    assert remaining[0]["paths"] == [
        {"id": escl_pid, "kind": "escl_manual", "label": "escl", "preferred": True}
    ]

    # Remove the last path: the scanner itself is deleted
    assert app_client.delete(f"/api/scanners/{sid}/paths/{escl_pid}").status_code == 204
    assert app_client.get("/api/scanners").json() == []
    assert app_client.get(f"/api/scanners/{sid}/options").status_code == 404


def test_missing_sane_way_is_reported_while_escl_answers_and_rebinds_per_path(
    app_client: TestClient, fake_scanimage: Path, mock_escl: Any
) -> None:
    """With a SANE way missing and an eSCL way answering, `/options` still works and names the
    missing way (`missing_path`); per-path rebind repairs only that SANE way."""
    usb1 = "epsonscan2:L3350 Series:X0TEST0001:esci2:usb:ES02AC:5127"
    usb2 = "epsonscan2:L3350 Series:X0TEST0001:esci2:usb:ES02AC:5128"
    other_usb = "epsonscan2:L3350 Series:X0TEST9999:esci2:usb:ES02AC:5129"
    _write_listing(fake_scanimage, [(usb1, "EPSON L3350 Series:X0TEST0001")])
    dev = Device()
    dev.caps = _caps_with_serial("X0TEST0001")
    mock_escl(dev)

    add_escl(app_client)
    scanner = add_sane(app_client, usb1).json()
    sid = scanner["id"]
    sane_pid, escl_pid = scanner["paths"][0]["id"], scanner["paths"][1]["id"]

    # USB replugged under a new device name (and a different scanner of the same model is present)
    _write_listing(
        fake_scanimage,
        [(other_usb, "EPSON L3350 Series:X0TEST9999")],
        options_ok=False,
    )
    # the eSCL way answers, and the options name the SANE way that moved
    opts = app_client.get(f"/api/scanners/{sid}/options")
    assert opts.status_code == 200 and opts.json()["resolutions"] == [300, 600]
    assert opts.json()["missing_path"] == sane_pid
    assert app_client.get(f"/api/scanners/{sid}/paths/{sane_pid}/options").status_code in (404, 405)

    # Different serial must NOT match our path on rebind
    assert app_client.post(f"/api/scanners/{sid}/paths/{sane_pid}/rebind").status_code == 409
    # eSCL path cannot be rebound
    assert app_client.post(f"/api/scanners/{sid}/paths/{escl_pid}/rebind").status_code == 409

    # Our device returns under usb2: per-path rebind matches by serial despite another unit
    _write_listing(
        fake_scanimage,
        [
            (other_usb, "EPSON L3350 Series:X0TEST9999"),
            (usb2, "EPSON L3350 Series:X0TEST0001"),
        ],
    )
    rebound = app_client.post(f"/api/scanners/{sid}/paths/{sane_pid}/rebind")
    assert rebound.status_code == 200
    assert device_of(app_client, sane_pid) == usb2
    assert device_of(app_client, escl_pid) == BASE
    assert app_client.get(f"/api/scanners/{sid}/options").json()["missing_path"] is None


def test_escl_serial_backfilled_on_scan_without_auto_merge(
    app_client: TestClient, fake_scanimage: Path, mock_escl: Any
) -> None:
    """/options reads stored eSCL capabilities without contacting the device; scanning backfills
    the reported pwg serial when NULL or changed without auto-merging, and manual merge keeps it."""
    usb = "epsonscan2:L3350 Series:X0TEST0001:esci2:usb:ES02AC:5127"
    _write_listing(fake_scanimage, [(usb, "EPSON L3350 Series:X0TEST0001")])
    usb_sid = add_sane(app_client, usb).json()["id"]

    # Add a legacy-style eSCL path whose capabilities initially had no SerialNumber
    dev = Device()
    mock_escl(dev)
    escl_sid = add_escl(app_client).json()["id"]
    assert escl_sid != usb_sid
    engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s:
        epath = s.scalar(select(ScannerPath).where(ScannerPath.scanner_id == escl_sid))
        assert epath is not None and epath.serial is None
        escl_pid = epath.id

    # /options reads stored capabilities and never contacts the device live
    dev.calls.clear()
    dev.caps = _caps_with_serial("X0TEST0001")
    r = app_client.get(f"/api/scanners/{escl_sid}/options")
    assert r.status_code == 200 and r.json()["resolutions"] == [300, 600]
    assert dev.calls == []
    with Session(engine) as s:
        assert s.get_one(ScannerPath, escl_pid).serial is None

    # A scan fetches live capabilities and backfills ScannerPath.serial without auto-merging
    scans.scan_job({"scanner_id": escl_sid, "dpi": 300, "mode": "color"})
    assert len(app_client.get("/api/scanners").json()) == 2  # never auto-merged
    with Session(engine) as s:
        assert s.get_one(ScannerPath, escl_pid).serial == "X0TEST0001"

    # A later scan seeing a changed serial updates ScannerPath.serial too
    dev.pages = 1
    dev.caps = _caps_with_serial("X0TEST0002")
    scans.scan_job({"scanner_id": escl_sid, "dpi": 300, "mode": "color"})
    with Session(engine) as s:
        assert s.get_one(ScannerPath, escl_pid).serial == "X0TEST0002"
    assert len(app_client.get("/api/scanners").json()) == 2  # still never auto-merged

    # Manual merge keeps the eSCL path's serial as-is
    merged = app_client.post(
        f"/api/scanners/{usb_sid}/merge", json={"other": escl_sid, "keep": "this"}
    )
    assert merged.status_code == 200
    with Session(engine) as s:
        assert s.get_one(ScannerPath, escl_pid).serial == "X0TEST0002"


def test_duplicate_url_or_device_returns_409_and_leaves_one_path(
    app_client: TestClient, fake_scanimage: Path, mock_escl: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix 2: adding the same URL or SANE device twice returns 409 scanner_exists and leaves one
    path — both via normal checks and when a race hits the partial unique index (IntegrityError)."""
    mock_escl(Device())
    r1 = add_escl(app_client)
    assert r1.status_code == 201
    dup_url = add_escl(app_client)
    assert (dup_url.status_code, dup_url.json()["detail"]) == (409, "scanner_exists")

    # Simulate a race bypassing the pre-check for eSCL attach and SANE add/rebind so IntegrityError
    # fires from the partial unique indexes and maps to 409 scanner_exists
    orig_add = scanners._attach_or_create

    def add_dup_escl(db: Session, name: str, path: ScannerPath) -> Any:
        path.url = BASE
        return orig_add(db, name, path)

    monkeypatch.setattr(scanners, "_attach_or_create", add_dup_escl)
    race_url = app_client.post("/api/scanners", json={"url": "https://other.test/eSCL"})
    assert (race_url.status_code, race_url.json()["detail"]) == (409, "scanner_exists")
    monkeypatch.setattr(scanners, "_attach_or_create", orig_add)

    _write_listing(
        fake_scanimage, [("fake:usb:1", "Acme Flatbed 1"), ("fake:usb:2", "Acme Flatbed 1")]
    )
    s1 = add_sane(app_client, "fake:usb:1")
    assert s1.status_code == 201
    dup_dev = add_sane(app_client, "fake:usb:1")
    assert (dup_dev.status_code, dup_dev.json()["detail"]) == (409, "scanner_exists")

    s2 = add_sane(app_client, "fake:usb:2").json()
    s2_pid = s2["paths"][0]["id"]
    monkeypatch.setattr(scanners, "_bound", lambda db: set())
    race_add = add_sane(app_client, "fake:usb:1")
    assert (race_add.status_code, race_add.json()["detail"]) == (409, "scanner_exists")
    race_rebind = app_client.post(
        f"/api/scanners/{s2['id']}/paths/{s2_pid}/rebind", json={"sane_device": "fake:usb:1"}
    )
    assert (race_rebind.status_code, race_rebind.json()["detail"]) == (409, "scanner_exists")

    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        urls = list(s.scalars(select(ScannerPath.url).where(ScannerPath.url == BASE)))
        devs = list(
            s.scalars(
                select(ScannerPath.sane_device).where(ScannerPath.sane_device == "fake:usb:1")
            )
        )
        assert urls == [BASE]
        assert devs == ["fake:usb:1"]


def test_patch_and_path_rebind_update_serial_unconditionally_and_reject_patch_path_id(
    app_client: TestClient, fake_scanimage: Path
) -> None:
    """/paths/{id}/rebind re-picks assign path.serial unconditionally (None when the newly picked
    device reports none), and ScannerPatch rejects sane_device and path_id."""
    usb1 = "epsonscan2:L3350 Series:X0TEST0001:esci2:usb:ES02AC:5127"
    usb2 = "epsonscan2:L3350 Series:X0TEST0002:esci2:usb:ES02AC:5128"
    _write_listing(
        fake_scanimage,
        [
            (usb1, "EPSON L3350 Series:X0TEST0001"),
            (usb2, "EPSON L3350 Series:X0TEST0002"),
            ("fake:usb:1", "Acme Flatbed 1"),
            ("fake:usb:2", "Acme Flatbed 1"),
        ],
    )
    created = add_sane(app_client, usb1).json()
    sid, pid = created["id"], created["paths"][0]["id"]
    engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s:
        assert s.get_one(ScannerPath, pid).serial == "X0TEST0001"

    # ScannerPatch no longer accepts path_id
    bad = app_client.patch(f"/api/scanners/{sid}", json={"sane_device": usb2, "path_id": pid})
    assert bad.status_code == 422

    # a re-pick to a device with no serial clears path.serial to None
    r = app_client.post(
        f"/api/scanners/{sid}/paths/{pid}/rebind", json={"sane_device": "fake:usb:1"}
    )
    assert r.status_code == 200 and device_of(app_client, pid) == "fake:usb:1"
    with Session(engine) as s:
        assert s.get_one(ScannerPath, pid).serial is None

    # /paths/{pid}/rebind manual re-pick to a device with a serial sets path.serial
    r2 = app_client.post(f"/api/scanners/{sid}/paths/{pid}/rebind", json={"sane_device": usb2})
    assert r2.status_code == 200 and device_of(app_client, pid) == usb2
    with Session(engine) as s:
        assert s.get_one(ScannerPath, pid).serial == "X0TEST0002"

    # /paths/{pid}/rebind manual re-pick back to a no-serial device clears path.serial to None
    r3 = app_client.post(
        f"/api/scanners/{sid}/paths/{pid}/rebind", json={"sane_device": "fake:usb:2"}
    )
    assert r3.status_code == 200 and device_of(app_client, pid) == "fake:usb:2"
    with Session(engine) as s:
        assert s.get_one(ScannerPath, pid).serial is None

    # Auto-rebind from a no-serial path to a newly listed Epson device also updates path.serial
    usb3 = "epsonscan2:L3350 Series:X0TEST0003:esci2:usb:ES02AC:5129"
    _write_listing(fake_scanimage, [(usb3, "EPSON L3350 Series:X0TEST0003")])
    r4 = app_client.post(f"/api/scanners/{sid}/paths/{pid}/rebind")
    assert r4.status_code == 200 and device_of(app_client, pid) == usb3
    with Session(engine) as s:
        assert s.get_one(ScannerPath, pid).serial == "X0TEST0003"


# m21 t03 scan fallback & resolution snap ------------------------------------------------------


def _run_scan_job(client: TestClient, job_id: str) -> None:
    """Run a scan job inline through the production `_job` ownership path."""
    engine = client.app.state.engine  # type: ignore[attr-defined]
    owner = "api:test"
    with Session(engine) as s, s.begin():
        row = s.get_one(Job, job_id)
        row.status = JobStatus.RUNNING
        row.owner = owner
        row.error = None
        payload = dict(row.payload)
    try:
        scans.scan_job({**payload, "_job": [job_id, owner]})
    except JobError as e:
        jobs._finish(engine, job_id, owner, str(e))
        raise
    jobs._finish(engine, job_id, owner, None)


def _add_dual_path_scanner(
    client: TestClient, fake: Path, mock_escl: Any
) -> tuple[str, str, Device]:
    """Register one scanner with Epson Scan 2 USB (preferred) and eSCL (fallback) via serial."""
    usb = "epsonscan2:L3350 Series:X0TEST0001:esci2:usb:ES02AC:5127"
    (fake / "options.txt").write_text(EPSON_OPTIONS)
    _write_listing(fake, [(usb, "EPSON L3350 Series:X0TEST0001")])
    dev = Device()
    dev.caps = _caps_with_serial("X0TEST0001")
    mock_escl(dev)
    add_escl(client, name="Living Room")
    created = add_sane(client, usb).json()
    assert [p["label"] for p in created["paths"]] == ["epsonscan2_usb", "escl"]
    dev.calls.clear()
    return created["id"], usb, dev


def test_scan_falls_back_to_escl_when_usb_missing(
    app_client: TestClient,
    fake_scanimage: Path,
    mock_escl: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review Focus 3: USB unplugged -> options and scan fall back to eSCL, recording codes only."""
    sid, usb, dev = _add_dual_path_scanner(app_client, fake_scanimage, mock_escl)
    _write_listing(fake_scanimage, [], options_ok=False)  # USB unplugged

    # /options falls back to stored eSCL capabilities without contacting the device live
    opts = app_client.get(f"/api/scanners/{sid}/options")
    assert opts.status_code == 200 and opts.json()["resolutions"] == [300, 600]
    assert dev.calls == []

    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)
    job = app_client.post(
        "/api/scans", json={"scanner_id": sid, "dpi": 300, "mode": "color"}
    ).json()
    _run_scan_job(app_client, job["id"])

    job_resp = app_client.get(f"/api/jobs/{job['id']}")
    assert job_resp.status_code == 200 and job_resp.json()["status"] == "done"
    payload = job_resp.json()["payload"]
    assert payload["path_kind"] == "escl_manual"
    assert payload["path_label"] == "escl"
    assert payload["fallback_reason"] == "scanner_device_missing"
    assert payload["resolution_used"] == 300
    assert payload["failed_label"] == "epsonscan2_usb"
    # Codes only: never expose serials, SANE device names, or scanner URLs/IPs
    for secret in ("X0TEST0001", usb, BASE, "192.168.1.50"):  # leak-scan: allow
        assert secret not in job_resp.text
    assert ("POST", "/ScanJobs") in dev.calls
    scan = app_client.get(f"/api/scans/{payload['scan_id']}").json()
    assert scan["dpi"] == 300


def test_empty_platen_does_not_fall_back(
    app_client: TestClient,
    fake_scanimage: Path,
    mock_escl: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review Focus 3: a real scan error (empty platen / feeder) stops without falling back."""
    sid, usb, dev = _add_dual_path_scanner(app_client, fake_scanimage, mock_escl)
    exe = fake_scanimage / "scanimage"
    exe.write_text(
        f'#!/bin/sh\ncase "$*" in\n'
        f"-f*) printf '{usb}|EPSON L3350 Series:X0TEST0001\\n';;\n"
        f"*-A*) cat {fake_scanimage}/options.txt;;\n"
        f"*) echo 'scanimage: sane_start: Document feeder out of documents' >&2; exit 1;;\nesac\n"
    )
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)
    job = app_client.post(
        "/api/scans", json={"scanner_id": sid, "dpi": 300, "mode": "color"}
    ).json()
    with pytest.raises(JobError, match="scanner_not_ready"):
        _run_scan_job(app_client, job["id"])
    assert dev.calls == []  # eSCL fallback was never contacted
    assert app_client.get("/api/scans").json()["items"] == []


def test_preferred_path_used_without_fallback_reason(
    app_client: TestClient,
    fake_scanimage: Path,
    mock_escl: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the preferred path succeeds, fallback_reason is null and fallbacks are untouched."""
    sid, usb, dev = _add_dual_path_scanner(app_client, fake_scanimage, mock_escl)
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)
    job = app_client.post(
        "/api/scans", json={"scanner_id": sid, "dpi": 600, "mode": "color"}
    ).json()
    _run_scan_job(app_client, job["id"])

    job_resp = app_client.get(f"/api/jobs/{job['id']}")
    assert job_resp.json()["status"] == "done"
    payload = job_resp.json()["payload"]
    assert payload["path_kind"] == "sane"
    assert payload["path_label"] == "epsonscan2_usb"
    assert payload["fallback_reason"] is None
    assert payload["resolution_used"] == 600
    assert dev.calls == []
    for secret in ("X0TEST0001", usb, BASE):
        assert secret not in job_resp.text


def test_resolution_snaps_to_nearest_supported(
    app_client: TestClient,
    fake_scanimage: Path,
    mock_escl: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review Focus 4: unsupported DPI on the used path snaps to nearest (ties pick higher)."""
    assert scans.snap_resolution(300, [300, 600]) == 300
    assert scans.snap_resolution(400, [300, 600]) == 300
    assert scans.snap_resolution(450, [300, 600]) == 600  # tie -> higher
    assert scans.snap_resolution(150, [100, 200]) == 200  # tie -> higher
    assert scans.snap_resolution(1200, [300, 600]) == 600
    assert scans.snap_resolution(75, [300, 600]) == 300

    sid, _, dev = _add_dual_path_scanner(app_client, fake_scanimage, mock_escl)
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)

    # Queue while USB (50..1200 dpi) is plugged in, then unplug before the worker runs
    job_near = app_client.post(
        "/api/scans", json={"scanner_id": sid, "dpi": 400, "mode": "color"}
    ).json()
    job_high = app_client.post(
        "/api/scans", json={"scanner_id": sid, "dpi": 1200, "mode": "color"}
    ).json()
    # Direct job row with tie DPI (450 between eSCL's 300 and 600)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        tie_scan_id = "01a00000-0000-7000-8000-000000000450"
        tie_job = Job(
            kind="scan",
            payload={"scanner_id": sid, "dpi": 450, "mode": "color", "scan_id": tie_scan_id},
        )
        s.add(tie_job)
        s.flush()
        tie_job_id, tie_payload = tie_job.id, dict(tie_job.payload)

    _write_listing(fake_scanimage, [], options_ok=False)  # USB gone -> falls back to eSCL

    for job_id, payload, expected in (
        (job_near["id"], job_near["payload"], 300),
        (tie_job_id, tie_payload, 600),
        (job_high["id"], job_high["payload"], 600),
    ):
        dev.pages = 1
        _run_scan_job(app_client, job_id)
        assert f"<scan:XResolution>{expected}</scan:XResolution>" in dev.bodies[-1]
        got_payload = app_client.get(f"/api/jobs/{job_id}").json()["payload"]
        assert got_payload["resolution_used"] == expected
        assert got_payload["fallback_reason"] == "scanner_device_missing"
        assert app_client.get(f"/api/scans/{payload['scan_id']}").json()["dpi"] == expected


def test_all_paths_unreachable_reports_last_error(
    app_client: TestClient,
    fake_scanimage: Path,
    mock_escl: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When every path fails with an unreachable/missing code, the last path's code is raised."""
    sid, usb, _ = _add_dual_path_scanner(app_client, fake_scanimage, mock_escl)
    _write_listing(fake_scanimage, [], options_ok=False)  # USB: scanner_device_missing

    # eSCL: connection refused -> scanner_unreachable (last error)
    def refused(req: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused")

    mock_escl(refused)
    with pytest.raises(JobError, match="scanner_unreachable"):
        scans.scan_job({"scanner_id": sid, "dpi": 300, "mode": "color"})

    # eSCL: HTTP 502 on POST /ScanJobs is unreachable too
    mock_escl(Device(posts=[502]))
    with pytest.raises(JobError, match="scanner_unreachable"):
        scans.scan_job({"scanner_id": sid, "dpi": 300, "mode": "color"})

    # Reverse last error: rank-0 Epson USB listed but cannot open (scanner_unreachable),
    # rank-2 SANE path unlisted (scanner_device_missing) -> reports scanner_device_missing
    _write_listing(fake_scanimage, [("fake:usb:1", "EPSON L3350 Series")])
    other_sid = add_sane(app_client, "fake:usb:1").json()["id"]
    app_client.delete(
        f"/api/scanners/{sid}/paths/{app_client.get('/api/scanners').json()[0]['paths'][1]['id']}"
    )
    app_client.post(f"/api/scanners/{sid}/merge", json={"other": other_sid, "keep": "this"})
    _write_listing(
        fake_scanimage, [(usb, "EPSON L3350 Series:X0TEST0001")], options_ok=False
    )  # usb listed (-A fails -> unreachable), fake:usb:1 unlisted (-> device_missing)
    with pytest.raises(JobError, match="scanner_device_missing"):
        scans.scan_job({"scanner_id": sid, "dpi": 300, "mode": "color"})
    assert app_client.get("/api/scans").json()["items"] == []
    # Settings offers the repair for the way that is gone, not the first SANE way
    paths = next(s for s in app_client.get("/api/scanners").json() if s["id"] == sid)["paths"]
    gone = next(p["id"] for p in paths if p["label"] == "sane")
    assert paths[0]["id"] != gone
    r = app_client.get(f"/api/scanners/{sid}/options")
    assert (r.status_code, r.json()["detail"]) == (409, "scanner_device_missing")
    assert r.json()["missing_path"] == gone


def test_sane_scan_timeout_does_not_fall_back(
    app_client: TestClient,
    fake_scanimage: Path,
    mock_escl: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TimeoutExpired during the actual SANE scan gives `scan_failed` (no fallback); a timeout
    during `-A` option probing still gives `scanner_unreachable` and falls back."""
    sid, _, dev = _add_dual_path_scanner(app_client, fake_scanimage, mock_escl)
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)
    real_run = subprocess.run

    def timeout_on_scan(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[Any]:
        if "--format=tiff" in cmd:
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 300))
        return real_run(cmd, **kw)

    monkeypatch.setattr(sane.subprocess, "run", timeout_on_scan)
    job = app_client.post(
        "/api/scans", json={"scanner_id": sid, "dpi": 300, "mode": "color"}
    ).json()
    with pytest.raises(JobError, match="scan_failed"):
        _run_scan_job(app_client, job["id"])
    assert dev.calls == []  # stalled USB scan never falls back to eSCL
    assert app_client.get("/api/scans").json()["items"] == []

    # Timeout during `-A` probe IS unreachable and falls back to eSCL
    def timeout_on_probe(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[Any]:
        if "-A" in cmd:
            raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 30))
        return real_run(cmd, **kw)

    monkeypatch.setattr(sane.subprocess, "run", timeout_on_probe)
    job2 = app_client.post(
        "/api/scans", json={"scanner_id": sid, "dpi": 300, "mode": "color"}
    ).json()
    _run_scan_job(app_client, job2["id"])
    got = app_client.get(f"/api/jobs/{job2['id']}").json()
    assert got["status"] == "done"
    assert got["payload"]["path_label"] == "escl"
    assert got["payload"]["fallback_reason"] == "scanner_unreachable"


def test_escl_post_timeout_reset_and_5xx_classification(
    app_client: TestClient,
    mock_escl: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On eSCL POST /ScanJobs, ReadTimeout/connection reset and any 5xx but 502/503 give
    `scan_failed` (no fallback, 504 included: the device may hold the job); only connect errors,
    DNS failures and HTTP 502 fall back; 503 stays busy."""
    url_a, url_b = "https://scanner-a.test/eSCL", "https://scanner-b.test/eSCL"
    dev_a, dev_b = Device(), Device()
    by_host = {"scanner-a.test": dev_a, "scanner-b.test": dev_b}
    post_fault: dict[str, Any] = {}

    def router(req: httpx2.Request) -> httpx2.Response:
        host = req.headers["host"]
        path = req.url.path.removeprefix("/eSCL")
        if (
            host == first_host
            and (req.method, path) == ("POST", "/ScanJobs")
            and "action" in post_fault
        ):
            action = post_fault["action"]
            if isinstance(action, Exception):
                raise action
            return httpx2.Response(int(action))
        return by_host[host](req)

    first_host = ""
    mock_escl(router)
    s1 = app_client.post("/api/scanners", json={"url": url_a}).json()["id"]
    s2 = app_client.post("/api/scanners", json={"url": url_b}).json()["id"]
    merged = app_client.post(f"/api/scanners/{s1}/merge", json={"other": s2, "keep": "this"}).json()
    first_url, second_url = (device_of(app_client, p["id"]) for p in merged["paths"])
    first_host = "scanner-a.test" if first_url == url_a else "scanner-b.test"
    second_dev = dev_b if second_url == url_b else dev_a
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)

    # Non-fallback errors on POST /ScanJobs: ReadTimeout, connection resets, HTTP 500, HTTP 503
    for fault, expected_code in (
        (httpx2.ReadTimeout("slow"), "scan_failed"),
        (httpx2.ReadError("connection reset"), "scan_failed"),
        (httpx2.RemoteProtocolError("peer closed"), "scan_failed"),
        (500, "scan_failed"),
        (504, "scan_failed"),
        (503, "scanner_busy"),
    ):
        post_fault["action"] = fault
        second_dev.calls.clear()
        job = app_client.post(
            "/api/scans", json={"scanner_id": s1, "dpi": 300, "mode": "color"}
        ).json()
        with pytest.raises(JobError, match=expected_code):
            _run_scan_job(app_client, job["id"])
        assert second_dev.calls == [], fault

    # Unreachable errors on path 0: ConnectError, ConnectTimeout, HTTP 502 -> fall back
    for fault in (
        httpx2.ConnectError("refused"),
        httpx2.ConnectTimeout("timeout"),
        502,
    ):
        post_fault["action"] = fault
        second_dev.calls.clear()
        second_dev.pages = 1
        job = app_client.post(
            "/api/scans", json={"scanner_id": s1, "dpi": 300, "mode": "color"}
        ).json()
        _run_scan_job(app_client, job["id"])
        got = app_client.get(f"/api/jobs/{job['id']}").json()
        assert got["status"] == "done", fault
        assert got["payload"]["fallback_reason"] == "scanner_unreachable", fault
        assert ("POST", "/ScanJobs") in second_dev.calls, fault

    # DNS failure on path 0 -> falls back to path 1
    post_fault.clear()
    second_dev.calls.clear()
    second_dev.pages = 1

    def resolve(host: str) -> list[str]:
        if host == first_host:
            raise OSError("dns failure")
        return ["192.168.1.50"]  # leak-scan: allow

    monkeypatch.setattr(outbound, "_resolve", resolve)
    job = app_client.post("/api/scans", json={"scanner_id": s1, "dpi": 300, "mode": "color"}).json()
    _run_scan_job(app_client, job["id"])
    got = app_client.get(f"/api/jobs/{job['id']}").json()
    assert got["status"] == "done"
    assert got["payload"]["fallback_reason"] == "scanner_unreachable"
    assert ("POST", "/ScanJobs") in second_dev.calls


def test_busy_usb_device_does_not_fall_back(
    app_client: TestClient,
    fake_scanimage: Path,
    mock_escl: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`Device busy` from scanimage is `scanner_busy` (the device is in use), not unreachable."""
    sid, usb, dev = _add_dual_path_scanner(app_client, fake_scanimage, mock_escl)
    (fake_scanimage / "scanimage").write_text(
        f'#!/bin/sh\ncase "$*" in\n-f*) printf "{usb}|EPSON L3350 Series:X0TEST0001\\n";;\n'
        f"*) echo 'scanimage: open of device {usb} failed: Device busy' >&2; exit 1;;\nesac\n"
    )
    with pytest.raises(JobError, match="scanner_busy"):
        sane.options(usb)
    with pytest.raises(JobError, match="scanner_busy"):
        scans.scan_job({"scanner_id": sid, "dpi": 300, "mode": "color"})
    assert dev.calls == []


def test_stall_then_device_not_back_fails_without_fallback(
    app_client: TestClient,
    fake_scanimage: Path,
    mock_escl: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After a stall and a USB reset, a device that has not come back is `scan_failed`: the
    reset device must not be tried again over eSCL."""
    sid, usb, dev = _add_dual_path_scanner(app_client, fake_scanimage, mock_escl)
    gone = fake_scanimage / "reset"
    (fake_scanimage / "scanimage").write_text(
        f'#!/bin/sh\ncase "$*" in\n'
        f'-f*) [ -e {gone} ] || printf "{usb}|EPSON L3350 Series:X0TEST0001\\n";;\n'
        f"*-A*) [ -e {gone} ] && exit 1; cat {fake_scanimage}/options.txt;;\n"
        f"*) echo 'Unable to send data' >&2; exit 1;;\nesac\n"
    )
    monkeypatch.setattr(sane, "RESET_SECONDS", 0)
    monkeypatch.setattr(sane, "usb_reset", lambda d: gone.touch() or True)
    with pytest.raises(JobError, match="scan_failed"):
        scans.scan_job({"scanner_id": sid, "dpi": 300, "mode": "color"})
    assert dev.calls == []


def test_unexpected_error_after_the_scan_removes_the_raw_file(
    app_client: TestClient,
    mock_escl: Any,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_escl(Device())
    sid = add_escl(app_client).json()["id"]

    def boom(*a: Any, **k: Any) -> None:
        raise RuntimeError("way removed mid-scan")

    monkeypatch.setattr(scans, "ingest", boom)
    with pytest.raises(RuntimeError):
        scans.scan_job({"scanner_id": sid, "dpi": 300, "mode": "color"})
    assert list((data_dir / "scans").iterdir()) == []


def test_error_after_the_scan_is_saved_keeps_the_raw_file(
    app_client: TestClient,
    mock_escl: Any,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once ingest saved the scan row, a later failure must not delete its raw file."""
    mock_escl(Device())
    sid = add_escl(app_client).json()["id"]
    real_ingest = scans.ingest

    def save_then_fail(*a: Any, **k: Any) -> None:
        real_ingest(*a, **k)
        raise RuntimeError("database is locked")

    monkeypatch.setattr(scans, "ingest", save_then_fail)
    with pytest.raises(RuntimeError):
        scans.scan_job({"scanner_id": sid, "dpi": 300, "mode": "color"})
    assert [f for f in (data_dir / "scans").iterdir() if not f.name.endswith(".preview.jpg")]


def test_escl_options_without_stored_capabilities_is_unreachable(
    app_client: TestClient, mock_escl: Any
) -> None:
    """A row with missing or partial capabilities answers a code, not a 500."""
    for caps in ({}, {"make_model": "Acme"}, {"resolutions": [300]}):
        with pytest.raises(JobError, match="scanner_unreachable"):
            escl.options(caps)
    mock_escl(Device())
    created = add_escl(app_client).json()
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.get_one(ScannerPath, created["paths"][0]["id"]).capabilities = {"make_model": "Acme"}
    r = app_client.get(f"/api/scanners/{created['id']}/options")
    assert (r.status_code, r.json()["detail"]) == (502, "scanner_unreachable")


# --- output format and connection (m41) ----------------------------------------------------


def _start(client: TestClient, sid: str, **kw: Any) -> Any:
    return client.post("/api/scans", json={"scanner_id": sid, "dpi": 300, "mode": "color", **kw})


def _png_way(client: TestClient, path_id: str) -> None:
    with Session(client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        way = s.get_one(ScannerPath, path_id)
        way.capabilities = {**(way.capabilities or {}), "formats": ["image/jpeg", "image/png"]}


def test_a_lossless_choice_is_not_scanned_over_a_jpeg_way(
    app_client: TestClient, fake_scanimage: Path, mock_escl: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid, _, dev = _add_dual_path_scanner(app_client, fake_scanimage, mock_escl)
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)
    tiffs = app_client.post(
        "/api/albums", json={"name": "A", "presets": {"export_format": "tiff"}}
    ).json()["id"]
    queued = [
        _start(app_client, sid, export_format="png").json(),
        _start(app_client, sid, album_id=tiffs).json(),
    ]
    assert [j["payload"]["lossless"] for j in queued] == [True, True]
    assert _start(app_client, sid, export_format="gif").status_code == 422
    _run_scan_job(app_client, _start(app_client, sid, export_format="png").json()["id"])
    [scan] = app_client.get("/api/scans").json()["items"]
    assert (scan["export_format"], scan["file_format"]) == ("png", "tiff")
    assert (scan["path_label"], scan["fallback_from"]) == ("epsonscan2_usb", None)

    _write_listing(fake_scanimage, [], options_ok=False)  # USB unplugged
    for kw in ({"export_format": "tiff"}, {"export_format": "png"}, {"album_id": tiffs}):
        r = _start(app_client, sid, **kw)
        assert (r.status_code, r.json()["detail"]) == (409, "scanner_lossless_unavailable")
    for job in queued:  # unplugged between the start and the scan
        with pytest.raises(JobError, match="scanner_lossless_unavailable"):
            _run_scan_job(app_client, job["id"])
    assert dev.calls == [] and len(app_client.get("/api/scans").json()["items"]) == 1

    # the scan's own choice wins over the album's
    job = _start(app_client, sid, album_id=tiffs, export_format="jpeg").json()
    _run_scan_job(app_client, job["id"])
    scan = app_client.get(f"/api/scans/{job['payload']['scan_id']}").json()
    assert (scan["export_format"], scan["file_format"]) == ("jpeg", "jpeg")
    assert (scan["path_label"], scan["fallback_from"]) == ("escl", "epsonscan2_usb")


def test_a_lossless_way_behind_a_jpeg_way_is_used(
    app_client: TestClient, mock_escl: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    dev = Device()
    dev.caps = _caps_with_serial("X0TEST0001")
    mock_escl(dev)
    add_escl(app_client)
    dev.caps = dev.caps.replace("image/jpeg", "image/png")
    created = app_client.post("/api/scanners", json={"url": "https://other.test/eSCL"}).json()
    assert len(created["paths"]) == 2
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)
    job = _start(app_client, created["id"], export_format="tiff")
    assert job.status_code == 202
    used: list[str] = []
    real = escl.scan
    monkeypatch.setattr(escl, "scan", lambda url, *a, **kw: used.append(url) or real(url, *a, **kw))
    _run_scan_job(app_client, job.json()["id"])
    assert used == ["https://other.test/eSCL"]


def test_a_way_that_lost_its_lossless_format_is_refused_before_the_scan(
    app_client: TestClient, mock_escl: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    dev = Device()  # gives JPEG only
    mock_escl(dev)
    created = add_escl(app_client).json()
    _png_way(app_client, created["paths"][0]["id"])  # but had PNG when it was added
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)
    job = _start(app_client, created["id"], export_format="tiff").json()
    with pytest.raises(JobError, match="scanner_lossless_unavailable"):
        _run_scan_job(app_client, job["id"])
    assert dev.bodies == [] and app_client.get("/api/scans").json()["items"] == []
    _run_scan_job(app_client, _start(app_client, created["id"]).json()["id"])
    assert len(app_client.get("/api/scans").json()["items"]) == 1


def test_a_busy_lossless_way_keeps_its_own_error(
    app_client: TestClient, fake_scanimage: Path, mock_escl: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid, _, dev = _add_dual_path_scanner(app_client, fake_scanimage, mock_escl)
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)
    job = _start(app_client, sid, export_format="tiff").json()

    def busy(*a: Any, **kw: Any) -> Path:
        raise JobError("scanner_busy")

    monkeypatch.setattr(sane, "scan", busy)
    with pytest.raises(JobError, match="scanner_busy"):
        _run_scan_job(app_client, job["id"])
    assert dev.calls == []


def test_a_scanner_that_only_gives_jpeg_scans_with_any_format(
    app_client: TestClient, mock_escl: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_escl(Device())
    sid = add_escl(app_client).json()["id"]
    monkeypatch.setitem(jobs.HANDLERS, "scan", jobs.noop)
    job = _start(app_client, sid, export_format="tiff").json()
    _run_scan_job(app_client, job["id"])
    [scan] = app_client.get("/api/scans").json()["items"]
    assert (scan["export_format"], scan["file_format"]) == ("tiff", "jpeg")


def test_connection_names_the_way_that_answers_now(
    app_client: TestClient, fake_scanimage: Path, mock_escl: Any
) -> None:
    sid, _, dev = _add_dual_path_scanner(app_client, fake_scanimage, mock_escl)

    def connection() -> Any:
        r = app_client.get(f"/api/scanners/{sid}/connection")
        assert r.status_code == 200
        return r.json()

    assert connection() == {
        "active": "epsonscan2_usb", "lossless": True, "missed": [], "lossless_way": True,
    }  # fmt: skip
    assert dev.calls == []  # stops at the first way that answers

    _write_listing(fake_scanimage, [], options_ok=False)
    over_wifi = {
        "active": "escl", "lossless": False, "missed": ["epsonscan2_usb"], "lossless_way": True,
    }  # fmt: skip
    assert connection() == over_wifi
    calls: list[str] = []

    def busy(req: httpx2.Request) -> httpx2.Response:
        calls.append(req.method)
        return httpx2.Response(503)

    mock_escl(busy)
    assert connection() == over_wifi and calls == ["GET"]  # busy is there, and not asked again

    mock_escl(lambda req: httpx2.Response(502))
    assert connection() == {
        "active": None, "lossless": False, "missed": ["epsonscan2_usb", "escl"],
        "lossless_way": True,
    }  # fmt: skip
    (fake_scanimage / "scanimage").write_text("#!/bin/sh\nexit 1\n")  # the listing itself fails
    assert connection()["active"] is None
    assert app_client.get("/api/scanners/nope/connection").status_code == 404


def test_connection_of_an_escl_only_scanner_asks_no_sane(
    app_client: TestClient, mock_escl: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_escl(Device())
    created = add_escl(app_client).json()
    monkeypatch.setattr(sane, "list_devices", lambda: pytest.fail("listed"))
    r = app_client.get(f"/api/scanners/{created['id']}/connection").json()
    assert r == {"active": "escl", "lossless": False, "missed": [], "lossless_way": False}
    _png_way(app_client, created["paths"][0]["id"])
    r = app_client.get(f"/api/scanners/{created['id']}/connection").json()
    assert (r["lossless"], r["lossless_way"]) == (True, True)


def test_reachable_never_raises(mock_escl: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    for error in (httpx2.ConnectError("x"), httpx2.ReadTimeout("x"), tls_error()):

        def fails(req: httpx2.Request, e: Exception = error) -> httpx2.Response:
            raise e

        mock_escl(fails)
        assert escl.reachable(BASE, True) is False
    mock_escl(lambda req: httpx2.Response(504))
    assert escl.reachable(BASE, True) is False
    mock_escl(lambda req: httpx2.Response(404))
    assert escl.reachable(BASE, True) is True
    monkeypatch.setattr(outbound, "_resolve", lambda host: ["127.0.0.1"])
    assert escl.reachable(BASE, True) is False  # not a LAN address: not asked


def tls_error() -> httpx2.ConnectError:
    e = httpx2.ConnectError("tls")
    e.__cause__ = ssl.SSLCertVerificationError("self-signed")
    return e
