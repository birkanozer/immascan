"""Driver onboarding: allowlist, upload, licence flag, preparation status. Files are synthetic
(never real Epson files)."""

import gzip
import hashlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from immascan_api import drivers

BUNDLE = gzip.compress(b"synthetic bundle")


@pytest.fixture(autouse=True)
def allowlist(monkeypatch: pytest.MonkeyPatch) -> str:
    sha = hashlib.sha256(BUNDLE).hexdigest()
    entry = {"name": "b.tar.gz", "version": "1.0", "arch": "amd64", "kind": "bundle",
             "sha256": sha, "size": len(BUNDLE), "page": "https://example.invalid/"}  # fmt: skip
    monkeypatch.setattr(drivers, "ALLOWLIST", [entry])
    monkeypatch.setattr(drivers, "BY_SHA", {sha: entry})
    return sha


def upload(client: TestClient, *files: tuple[str, bytes]) -> list[dict[str, object]]:
    r = client.post("/api/drivers/files", files=[("files", f) for f in files])
    assert r.status_code == 200, r.text
    items: list[dict[str, object]] = r.json()["items"]
    return items


def test_real_allowlist_is_well_formed() -> None:
    entries = json.loads(Path(drivers.__file__).with_name("drivers_allowlist.json").read_text())
    for e in entries:
        assert set(e) == {"name", "version", "arch", "kind", "sha256", "size", "page"}
        assert e["kind"] in ("bundle", "source", "plugin") and len(e["sha256"]) == 64


def test_upload_keeps_only_allowlisted_files(
    app_client: TestClient, data_dir: Path, allowlist: str
) -> None:
    items = upload(
        app_client,
        ("b.tar.gz", BUNDLE),
        ("other.tar.gz", gzip.compress(b"tampered")),
        ("x.png", b"\x89PNG\r\n\x1a\n"),
    )
    assert [(i["result"], i["error"]) for i in items] == [
        ("accepted", None), ("unknown", None), (None, "unsupported_file_type")
    ]  # fmt: skip
    assert [p.name for p in (data_dir / "drivers" / "files").iterdir()] == [allowlist]
    assert not list((data_dir / "drivers" / "incoming").iterdir())
    assert upload(app_client, ("again.tar.gz", BUNDLE))[0]["result"] == "duplicate"
    got = app_client.get("/api/drivers").json()
    assert [f["sha256"] for f in got["files"]] == [allowlist]
    assert got["status"] == {
        "state": "absent", "version": None, "arch": None, "plugin": False,
        "prepared_at": None, "log_tail": [], "restart_needed": True,
    }  # fmt: skip
    assert app_client.delete(f"/api/drivers/files/{allowlist}").status_code == 204
    assert app_client.delete(f"/api/drivers/files/{allowlist}").status_code == 404
    assert app_client.delete("/api/drivers/files/..%2fsecret.key").status_code == 404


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
    assert len(status["log_tail"]) == drivers.LOG_LINES and status["restart_needed"] is False
    assert app_client.post("/api/drivers/retry").status_code == 204  # a failure is not retried
    assert (files / drivers.RETRY).read_text()  # alone: the user asks, prep sees a new token
    assert app_client.get("/api/drivers").json()["status"]["restart_needed"] is True
    manifest["retry"] = (files / drivers.RETRY).read_text()
    (out / "manifest.json").write_text(json.dumps(manifest))
    assert app_client.get("/api/drivers").json()["status"]["restart_needed"] is False
    assert app_client.put("/api/drivers/licence", json={"accepted": False}).status_code == 204
    assert app_client.get("/api/drivers").json()["status"]["restart_needed"] is True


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
