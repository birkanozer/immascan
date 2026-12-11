"""eSCL client, SANE driver, scanner registry and scan job, against a mocked eSCL device and a
fake `scanimage`. All data is synthetic; no real device address appears here."""

import io
import ssl
import stat
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from immascan_api import escl, jobs, outbound, sane, scans
from immascan_api.jobs import JobError
from immascan_api.models import Job, Scan, Scanner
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


def add_escl(client: TestClient, **kw: Any) -> Any:
    return client.post("/api/scanners", json={"url": BASE, **kw})


def test_registry_add_list_options_delete(app_client: TestClient, mock_escl: Any) -> None:
    mock_escl(Device())
    r = add_escl(app_client)
    assert r.status_code == 201 and r.json()["name"] == "Acme Test Series"
    sid = r.json()["id"]
    assert add_escl(app_client).status_code == 409  # same URL
    assert app_client.get("/api/scanners").json() == [
        {
            "id": sid,
            "kind": "escl_manual",
            "name": "Acme Test Series",
            "model": "Acme Test Series",
            "device": BASE,
            "presets": {"dpi": None, "mode": None, "auto_colour": None},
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
        row = s.get(Scanner, r.json()["id"])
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
    sid = add_sane(app_client).json()["id"]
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
    assert app_client.post(f"{url}/rebind").json()["device"] == "fake:usb:2"
    listing(fake_scanimage, "a", "b")  # two candidates: no guessing
    assert app_client.post(f"{url}/rebind").json()["detail"] == "scanner_device_ambiguous"
    listing(fake_scanimage, "fake:usb:2", "fake:usb:3")  # still listed: a passing failure
    assert app_client.post(f"{url}/rebind").json()["detail"] == "scanner_device_ambiguous"
    r = app_client.get(f"{url}/options")
    assert (r.status_code, r.json()["detail"]) == (502, "scanner_unreachable")
    # or the user picks the device by hand
    assert (
        app_client.patch(url, json={"sane_device": "fake:usb:3"}).json()["device"] == "fake:usb:3"
    )
    assert app_client.patch(url, json={"sane_device": "zz"}).json()["detail"] == (
        "scanner_not_detected"
    )


def test_rebind_needs_the_only_missing_row_of_its_model(
    app_client: TestClient, fake_scanimage: Path
) -> None:
    listing(fake_scanimage, "fake:usb:1", "fake:usb:2")
    one, two = (add_sane(app_client, d).json()["id"] for d in ("fake:usb:1", "fake:usb:2"))
    listing(fake_scanimage, "fake:usb:7")  # both twins gone, one new device: which is it?
    assert app_client.post(f"/api/scanners/{one}/rebind").status_code == 409
    assert app_client.post(f"/api/scanners/{two}/rebind").status_code == 409
    listing(fake_scanimage, "fake:usb:1", "fake:usb:7")  # only `two` is missing
    assert app_client.post(f"/api/scanners/{two}/rebind").json()["device"] == "fake:usb:7"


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
