"""Driver onboarding: allowlist, upload, licence flag, preparation status. Files are synthetic
(never real Epson files)."""

import gzip
import hashlib
import json
import os
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from immascan_api import drivers, sane
from immascan_api.models import Scanner, ScannerPath
from sqlalchemy.orm import Session
from test_albums import engine_of

BUNDLE = gzip.compress(b"synthetic bundle")
OTHER = gzip.compress(b"synthetic source")  # allowlisted for arm64 only
OTHER_SHA = hashlib.sha256(OTHER).hexdigest()


@pytest.fixture(autouse=True)
def allowlist(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    sha = hashlib.sha256(BUNDLE).hexdigest()
    entry = {"name": "b.tar.gz", "version": "1.0", "arch": "amd64", "kind": "bundle",
             "sha256": sha, "size": len(BUNDLE)}  # fmt: skip
    other = {**entry, "name": "s.tar.gz", "arch": "arm64", "kind": "source", "sha256": OTHER_SHA,
             "size": len(OTHER)}  # fmt: skip
    monkeypatch.setattr(drivers, "FILES", [entry, other])
    monkeypatch.setattr(drivers, "BY_SHA", {sha: entry, OTHER_SHA: other})
    monkeypatch.setattr(drivers, "NAMES", {"b.tar.gz", "s.tar.gz"})
    monkeypatch.setattr(drivers, "RELEASES", {"1.0": ["04b8:0001", "04b8:1407"],
                                              "0.5": ["04b8:0001"]})  # fmt: skip
    monkeypatch.setattr(drivers, "MODELS", {"L3350": {"usb": "04b8:1407", "source": "x"}})
    monkeypatch.setattr(drivers, "ARCH", "amd64")
    monkeypatch.setattr(sane, "SYS_USB", tmp_path / "no-usb")  # never this machine's devices
    return sha


def upload(client: TestClient, *files: tuple[str, bytes]) -> list[dict[str, object]]:
    r = client.post("/api/drivers/files", files=[("files", f) for f in files])
    assert r.status_code == 200, r.text
    items: list[dict[str, object]] = r.json()["items"]
    return items


def test_real_allowlist_is_well_formed() -> None:
    allow = json.loads(Path(drivers.__file__).with_name("drivers_allowlist.json").read_text())
    entries = allow["files"]
    keys = {"brand", "product", "name", "version", "arch", "kind", "sha256", "size"}
    for e in entries:
        assert set(e) == keys and len(e["sha256"]) == 64 and e["version"] in allow["releases"]
        assert allow["brands"][e["brand"]]["status"] == "supported"
        assert e["kind"] in ("bundle", "core", "plugin", "source")
    for b in allow["brands"].values():  # each brand links its own official driver site
        assert set(b) == {"name", "driver", "site", "status"} and b["site"].startswith("https://")
        assert b["status"] in ("supported", "planned")
    assert [k for k, b in allow["brands"].items() if b["status"] == "supported"] == ["epson"]
    assert len({e["sha256"] for e in entries}) == len(entries)
    for ids in allow["releases"].values():
        assert ids and all(re.fullmatch(r"04b8:[0-9a-f]{4}", u) for u in ids)
    for name, m in allow["models"].items():  # hand-kept: each with where its id comes from
        assert drivers.model_key(name) == name and m["source"]
        assert m["usb"] in allow["releases"]["6.7.94.0"]
    assert "04b8:1407" not in allow["releases"]["6.7.80.0"]  # the user's report: no L3350


def usb_device(root: Path, name: str, vendor: str, product: str, label: str | None) -> None:
    d = root / name
    d.mkdir(parents=True)
    (d / "idVendor").write_text(vendor + "\n")
    (d / "idProduct").write_text(product + "\n")
    if label:
        (d / "product").write_text(label + "\n")


def test_connected_scanners_and_the_releases_that_support_them(
    app_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "usb"
    usb_device(root, "1-1", "1d6b", "0002", "hub")  # another vendor: ignored
    usb_device(root, "1-2", "04b8", "1407", "L3350 Series")
    usb_device(root, "1-3", "04b8", "9999", None)  # e.g. a printer or a newer model
    monkeypatch.setattr(sane, "SYS_USB", root)
    with Session(engine_of(app_client)) as s, s.begin():
        for i, model in enumerate(("EPSON L3350 Series", "EPSON ET-9999 Series", "Acme Series")):
            s.add(Scanner(id=f"s{i}", name="x"))
            s.add(
                ScannerPath(
                    scanner_id=f"s{i}",
                    kind="escl_manual",
                    url=f"https://{i}/eSCL",
                    capabilities={"make_model": model},
                )
            )
    got = app_client.get("/api/drivers").json()
    assert got["scanners"] == [
        {"name": "L3350 Series", "usb": "04b8:1407", "releases": ["1.0"]},  # also over Wi-Fi: once
        {"name": "04b8:9999", "usb": "04b8:9999", "releases": []},  # no known release has it
        {"name": "EPSON ET-9999 Series", "usb": None, "releases": None},  # cannot tell: no guess
    ]  # another brand is not Epson Scan 2's business
    assert got["releases"] == [
        {"version": "1.0", "devices": 2, "models": ["L3350"]},
        {"version": "0.5", "devices": 1, "models": []},
    ]
    assert "usb" not in got["allowlist"][0]
    assert {b["id"]: b["status"] for b in got["brands"]} == {
        "epson": "supported", "hp": "planned", "canon": "planned", "brother": "planned"
    }  # fmt: skip


def test_upload_keeps_only_allowlisted_files(
    app_client: TestClient, data_dir: Path, allowlist: str
) -> None:
    items = upload(
        app_client,
        ("b.tar.gz", BUNDLE),
        ("other.tar.gz", gzip.compress(b"tampered")),
        ("x.png", b"\x89PNG\r\n\x1a\n"),
    )
    assert [(i["result"], i["reason"], i["error"]) for i in items] == [
        ("accepted", None, None), ("rejected", "driver_unknown_file", None),
        ("rejected", "driver_unknown_file", None),
    ]  # fmt: skip
    assert sorted(p.name for p in (data_dir / "drivers" / "files").iterdir()) == [
        allowlist,
        drivers.RETRY,
    ]  # an accepted file asks for a preparation even when one failed on that name before
    assert not list((data_dir / "drivers" / "incoming").iterdir())
    assert upload(app_client, ("again.tar.gz", BUNDLE))[0]["result"] == "duplicate"
    got = app_client.get("/api/drivers").json()
    assert [f["sha256"] for f in got["files"]] == [allowlist]
    assert got["status"] == {
        "state": "absent", "version": None, "arch": None, "plugin": False,
        "prepared_at": None, "log_tail": [], "pending": True, "stalled": False, "unused": [],
        "kept": None,
    }  # fmt: skip
    assert app_client.delete(f"/api/drivers/files/{allowlist}").status_code == 204
    assert app_client.delete(f"/api/drivers/files/{allowlist}").status_code == 404
    assert app_client.delete("/api/drivers/files/..%2fsecret.key").status_code == 404


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("b.tar.gz", "driver_damaged"),  # a known name, other content: incomplete download
        ("b (1).tar.gz", "driver_damaged"),  # the browser's name for a second download
        ("epsonscan2-bundle-0.9.x86_64.deb (2).tar.gz", "driver_unknown_version"),
        ("epsonscan2-bundle-1.0.x86_64.deb.tar", "driver_unpacked"),  # Windows' archive view
        ("install.sh", "driver_unpacked"),
        ("epsonscan2-bundle-1.0.x86_64.rpm.tar.gz", "driver_wrong_package"),
        ("epsonscan2-bundle-1.0.aarch64.deb.tar.gz", "driver_wrong_package"),
        ("epsonscan2-bundle-0.9.x86_64.deb.tar.gz", "driver_unknown_version"),
        ("epsonscan2_0.9-1_amd64.deb", "driver_unknown_version"),
        ("epsonscan2-non-free-plugin_1.0.0.5-1_amd64.deb", "driver_unknown_version"),
        ("EPSONSCAN2-1.1-1.SRC.TAR.GZ", "driver_unknown_version"),
        ("hplip-3.24.4.run", "driver_unknown_file"),
        ("backup.tar", "driver_unknown_file"),
        ("setup.sh", "driver_unknown_file"),
        (None, "driver_unknown_file"),
    ],
)  # fmt: skip
def test_why_a_file_was_refused(name: str | None, reason: str) -> None:
    assert drivers.why(name) == reason  # only the message depends on the name, never acceptance


def test_refusals_over_the_api(app_client: TestClient, data_dir: Path) -> None:
    items = upload(
        app_client,
        ("epsonscan2-bundle-0.9.x86_64.deb.tar.gz", gzip.compress(b"x")),
        ("epsonscan2-bundle-1.0.x86_64.deb.tar", b"ustar"),  # fails the magic check, still named
        ("s.tar.gz", OTHER),  # genuine, but for arm64
        ("epsonscan2-bundle-0.8.x86_64.deb.tar.gz", gzip.compress(b"x") + bytes(100)),  # too big
    )
    assert [(i["result"], i["reason"], i["error"]) for i in items] == [
        ("rejected", "driver_unknown_version", None), ("rejected", "driver_unpacked", None),
        ("rejected", "driver_wrong_arch", None), ("rejected", "driver_unknown_version", None),
    ]  # fmt: skip
    assert items[2]["file"]["arch"] == "arm64"  # type: ignore[index]
    assert not list((data_dir / "drivers" / "files").iterdir())
    got = app_client.get("/api/drivers").json()
    assert got["arch"] == "amd64" and got["files"] == []


def test_licence_retry_and_status(
    app_client: TestClient, data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = data_dir / "drivers" / "files"
    assert files.is_dir()  # made at start-up, so the drivers service's mount is not root-owned
    assert app_client.put("/api/drivers/licence", json={"accepted": True}).status_code == 204
    assert (files / drivers.LICENCE).is_file()  # next to the uploads: the only folder prep reads
    assert app_client.get("/api/drivers").json()["licence_accepted"] is True
    monkeypatch.setenv("IMMASCAN_DRIVERS", str(tmp_path / "volume"))  # read-only in the app
    out = tmp_path / "volume" / "epsonscan2"
    out.mkdir(parents=True)
    manifest = {"status": "failed", "inputs": [], "licence": True, "retry": None}
    (out / "manifest.json").write_text(json.dumps(manifest))
    (out / "prepare.log").write_text("".join(f"line {i}\n" for i in range(30)))
    status = app_client.get("/api/drivers").json()["status"]
    assert status["state"] == "failed" and status["log_tail"][-1] == "line 29"
    assert len(status["log_tail"]) == drivers.LOG_LINES and status["pending"] is False
    assert app_client.post("/api/drivers/retry").status_code == 204  # a failure is not retried
    assert (files / drivers.RETRY).read_text()  # alone: the user asks, prep sees a new token
    assert app_client.get("/api/drivers").json()["status"]["pending"] is True
    manifest["retry"] = (files / drivers.RETRY).read_text()
    (out / "manifest.json").write_text(json.dumps(manifest))
    assert app_client.get("/api/drivers").json()["status"]["pending"] is False
    assert app_client.put("/api/drivers/licence", json={"accepted": False}).status_code == 204
    status = app_client.get("/api/drivers").json()["status"]
    assert status["pending"] is True and status["stalled"] is False  # the watcher is on it

    def stalled() -> bool:
        return bool(app_client.get("/api/drivers").json()["status"]["stalled"])

    old = time.time() - drivers.STALL_SECONDS - 1
    for p in (files, *files.iterdir()):
        os.utime(p, (old, old))
    log = out / "prepare.log"
    os.utime(log, (old - 1, old - 1))  # the last run was before the change
    assert stalled()  # unchanged for long: the drivers service is not running
    os.utime(log)  # a run started after the change and is writing its log (a source build)
    assert not stalled()
    cut = time.time() - drivers.PREPARING_SECONDS - 1
    os.utime(log, (cut, cut))
    for p in (files, *files.iterdir()):  # the run started after the change, then went silent
        os.utime(p, (cut - 1, cut - 1))
    assert stalled()  # that run went silent long ago: cut off, the service is gone


def test_shared_names_match_the_preparation_script() -> None:
    from immascan_api import drivers_prepare

    assert (drivers.LICENCE, drivers.RETRY) == (drivers_prepare.LICENCE, drivers_prepare.RETRY)


def test_routes_need_a_session(anon_client: TestClient) -> None:
    assert anon_client.get("/api/drivers").status_code == 401


def test_network_scanners_are_lan_ipv4_only(app_client: TestClient, data_dir: Path) -> None:
    a, b, public = "192.168.1.60", "10.0.0.9", "8.8.8.8"  # leak-scan: allow
    assert app_client.put("/api/drivers/network", json={"ips": [a, f" {b}", a]}).status_code == 204
    conf = data_dir / "drivers" / "home" / ".epsonscan2" / "Network" / "epsonscan2.conf"
    assert conf.read_text() == f"[Network]\n{a}\n{b}\n"
    assert app_client.get("/api/drivers").json()["network"] == [a, b]
    for bad in (public, "127.0.0.1", "scanner.local", f"{a}\n{public}"):
        r = app_client.put("/api/drivers/network", json={"ips": [bad]})
        assert (r.status_code, r.json()["detail"]) == (422, "invalid_scanner_url")
    assert app_client.put("/api/drivers/network", json={"ips": []}).status_code == 204
    assert app_client.get("/api/drivers").json()["network"] == []
