import base64
import contextlib
import datetime
import ftplib
import ipaddress
import json
import logging
import os
import socket
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx2 as httpx
import numpy as np
import pytest
import pyvips
import smbprotocol.exceptions
from conftest import write_jpeg
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from immascan_api import embeddings, jobs, outbound, transports, vault
from immascan_api.exports import filename, provision, run_export
from immascan_api.models import Export, ExportHash, ExportTarget, Job, OrientationLog, Photo, Scan
from immascan_api.transports import (
    FolderTransport,
    FtpTransport,
    ImmichTransport,
    SftpTransport,
    SmbTransport,
    TransportError,
    fingerprint,
    load_key,
)
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler, TLS_FTPHandler
from pyftpdlib.servers import ThreadedFTPServer
from sftp_server import PASSWORD, USER, SftpServer
from sqlalchemy.orm import Session


@pytest.fixture(autouse=True)
def hold_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests run export jobs themselves; the dispatcher must not race them."""
    monkeypatch.setattr(jobs, "_claim", lambda *a: None)


PUBLIC = "93.184.216.34"  # leak-scan: allow


@pytest.fixture(autouse=True)
def dns(monkeypatch: pytest.MonkeyPatch) -> Callable[[ipaddress._BaseAddress], bool]:
    """Fake names resolve to a public address, IP literals to themselves, anything else not at
    all. The loopback test servers stay reachable; every other blocked range is still refused."""
    known = {"immich.test", "nas"}

    def resolve(host: str) -> list[str]:
        if host in known:
            return [PUBLIC]
        try:
            return [str(ipaddress.ip_address(host))]
        except ValueError:
            raise OSError("no dns") from None

    real = outbound._blocked
    monkeypatch.setattr(outbound, "_resolve", resolve)
    monkeypatch.setattr(outbound, "_blocked", lambda ip: not ip.is_loopback and real(ip))
    return real  # type: ignore[no-any-return]


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    r = tmp_path / "export-root"
    r.mkdir()
    monkeypatch.setenv("IMMASCAN_EXPORT_ROOT", str(r))
    return r


def add_photo(client: TestClient, data: Path, **kw: object) -> str:
    """A ready photo whose render is a stand-in JPEG file under the data dir."""
    engine = client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        scan = Scan(source="import", path="scans/a.tif", width=10, height=10)
        s.add(scan)
        s.flush()
        (data / "r").mkdir(exist_ok=True)
        write_jpeg(data / "r" / "p.jpg")
        pyvips.Image.black(8, 8, bands=3).tiffsave(str(data / "r" / "m.tif"))  # tagged on export
        photo = Photo(
            scan_id=scan.id,
            index=0,
            rect={},
            master_path="r/m.tif",
            render_path="r/p.jpg",
            status="ready",
            date_kind="exact",
            date_from="1975-06-01",
            place_name="Izmir / Konak",
            phash="aa",
            dhash="bb",
            **kw,
        )
        s.add(photo)
        s.flush()
        return photo.id


def folder_target(client: TestClient, path: str = "inbox") -> str:
    r = client.post("/api/targets", json={"kind": "folder", "name": "f", "config": {"path": path}})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def run(client: TestClient, data: Path, photo_ids: list[str], target_id: str, **opt: object) -> str:
    r = client.post(
        "/api/exports", json={"photo_ids": photo_ids, "target_id": target_id, "options": opt}
    )
    assert r.status_code == 202, r.text
    engine = client.app.state.engine
    with Session(engine) as s:
        job = s.get(Job, r.json()["job_id"])
        assert job is not None
        with contextlib.suppress(jobs.JobError):  # failures are asserted on the rows
            run_export(job.payload)
    return str(r.json()["job_id"])


# --- secrets -------------------------------------------------------------------------------


def test_vault_round_trip_and_key_binding() -> None:
    token = vault.seal(b"k" * 32, "hunter2")
    assert b"hunter2" not in token
    assert vault.unseal(b"k" * 32, token) == "hunter2"
    with pytest.raises(Exception):  # noqa: B017 - InvalidToken
        vault.unseal(b"j" * 32, token)


def test_secret_is_write_only_and_encrypted(app_client: TestClient, root: Path) -> None:
    body = {
        "kind": "ftp",
        "name": "nas",
        "config": {"host": "h", "username": "u"},
        "secret": "s3cret-pw",  # leak-scan: allow (test-only fake)
    }
    r = app_client.post("/api/targets", json=body)
    assert r.status_code == 201 and r.json()["has_secret"] is True
    tid = r.json()["id"]
    listing = app_client.get("/api/targets")
    assert "s3cret-pw" not in listing.text and "secret" not in listing.json()[0]
    assert "s3cret-pw" not in app_client.patch(f"/api/targets/{tid}", json={"name": "n2"}).text
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        t = s.get(ExportTarget, tid)
        assert t is not None and t.secret is not None and b"s3cret-pw" not in t.secret
    assert app_client.post("/api/targets", json=body | {"extra": 1}).status_code == 422


def test_validation_errors_do_not_echo_the_secret(app_client: TestClient) -> None:
    body = {"kind": "bogus", "name": "x", "config": {}}
    body["secret"] = "zzz-top"  # leak-scan: allow (test-only fake)
    r = app_client.post("/api/targets", json=body)
    assert r.status_code == 422 and "zzz-top" not in r.text


# --- folder --------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["../x", "a/../../x", "/etc", "/"])
def test_folder_path_must_stay_under_root(app_client: TestClient, root: Path, path: str) -> None:
    r = app_client.post(
        "/api/targets", json={"kind": "folder", "name": "f", "config": {"path": path}}
    )
    assert r.status_code == 422 and r.json()["detail"] == "path_outside_root"


def test_folder_symlink_escape_rejected(root: Path, tmp_path: Path) -> None:
    (tmp_path / "outside").mkdir()
    (root / "link").symlink_to(tmp_path / "outside")
    with pytest.raises(TransportError, match="path_outside_root"):
        FolderTransport(root, "link")
    assert FolderTransport(root, "sub/dir").dir == (root / "sub" / "dir").resolve()


def test_folder_export_end_to_end(app_client: TestClient, root: Path, data_dir: Path) -> None:
    vec = np.arange(384, dtype=np.float32).tobytes()
    pid = add_photo(app_client, data_dir, embedding=vec, embedding_model=embeddings.MODEL_ID)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.add(OrientationLog(photo_id=pid, scan_id="s", rotation=0, unsure=True, data={}))
    run(app_client, data_dir, [pid], folder_target(app_client), include_master=True)
    names = sorted(p.name for p in (root / "inbox").iterdir())
    assert names == ["1975-06-01_Izmir_Konak_001-master.tif", "1975-06-01_Izmir_Konak_001.jpg"]
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        e = s.query(Export).one()
        photo = s.get(Photo, pid)
        assert e.status == "done" and e.attempts == 1 and photo is not None
        assert photo.status == "exported" and photo.exported_at
        assert s.query(OrientationLog).one().final_rotation == 0  # the debug log: kept
        h = s.query(ExportHash).one()
        assert (h.phash, h.embedding, h.embedding_model) == ("aa", vec, embeddings.MODEL_ID)


def test_a_photo_without_hashes_is_hashed_on_export(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    pid = add_photo(app_client, data_dir)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        photo = s.get_one(Photo, pid)
        photo.phash = photo.dhash = None  # its render was still pending
    run(app_client, data_dir, [pid], folder_target(app_client))
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        h = s.query(ExportHash).one()
        assert len(h.phash) == len(h.dhash) == 16  # of what was sent: a later rescan is caught


def test_filename_collision_gets_suffix(app_client: TestClient, root: Path, data_dir: Path) -> None:
    pid = add_photo(app_client, data_dir)
    tid = folder_target(app_client)
    run(app_client, data_dir, [pid], tid)
    run(app_client, data_dir, [pid], tid)
    assert len(list((root / "inbox").iterdir())) == 2


def test_failed_export_is_retried_by_the_job(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    pid = add_photo(app_client, data_dir)
    tid = folder_target(app_client)
    (data_dir / "r" / "p.jpg").unlink()  # the render is missing: upload_failed
    job = run(app_client, data_dir, [pid], tid)
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        e = s.query(Export).one()
        assert (e.status, e.error) == ("failed", "upload_failed")
        photo = s.get(Photo, pid)
        assert photo is not None and photo.status == "ready"  # never marked exported
        payload = s.get(Job, job).payload  # type: ignore[union-attr]
    write_jpeg(data_dir / "r" / "p.jpg")
    run_export(payload)
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        e = s.query(Export).one()
        assert (e.status, e.attempts, e.error) == ("done", 2, None)


def test_export_reports_progress_per_photo(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[float] = []
    monkeypatch.setattr(jobs, "report", lambda _p, f: seen.append(f) or True)
    ids = [add_photo(app_client, data_dir) for _ in range(2)]
    tid = folder_target(app_client)
    (data_dir / "r" / "p.jpg").unlink()  # both share this render: both fail, still counted
    run(app_client, data_dir, ids, tid)
    assert seen == [0.5, 1.0]


def test_export_rejects_unready_photo(app_client: TestClient, root: Path, data_dir: Path) -> None:
    pid = add_photo(app_client, data_dir)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        photo = s.get(Photo, pid)
        assert photo is not None
        photo.status = "review"
    r = app_client.post(
        "/api/exports", json={"photo_ids": [pid], "target_id": folder_target(app_client)}
    )
    assert r.status_code == 409 and r.json()["detail"] == "photo_not_ready"


def test_handler_is_registered_with_the_dispatcher() -> None:
    assert jobs.HANDLERS["export"] is run_export
    # (a worker process cannot be pointed at the test's data dir, so the job itself is run
    # in-process by the tests above)


def test_filename_template() -> None:
    p = Photo(index=4, date_kind="year", date_from="1975-01-01", place_name=None)
    assert filename("{date}_{place}_{seq}", p) == "1975_unknown_005"
    assert filename("../{bad}", p) == "1975_unknown_005"  # unknown token: default template
    assert "/" not in filename("a/../b", p) and not filename("../../x", p).startswith(".")


# --- SFTP ----------------------------------------------------------------------------------


@pytest.fixture
def sftp(tmp_path: Path) -> Iterator[tuple[SftpServer, Path]]:
    srv_root = tmp_path / "sftp-root"
    srv_root.mkdir()
    srv = SftpServer(srv_root)
    yield srv, srv_root
    srv.close()


def sftp_cfg(srv: SftpServer, **kw: object) -> dict[str, object]:
    return {"host": "127.0.0.1", "port": srv.port, "username": USER, "path": "in/box"} | kw


def test_sftp_trust_on_first_use(sftp: tuple[SftpServer, Path], tmp_path: Path) -> None:
    srv, srv_root = sftp
    pinned: list[str] = []
    src = tmp_path / "a.jpg"
    src.write_bytes(b"x" * 5000)
    with SftpTransport(sftp_cfg(srv), PASSWORD, pinned.append) as t:
        assert not t.exists("a.jpg")
        assert t.put(src, "a.jpg")
        assert t.exists("a.jpg")
    assert pinned == [fingerprint(srv.key)]
    assert (srv_root / "in/box/a.jpg").read_bytes() == b"x" * 5000
    assert not list((srv_root / "in/box").glob(".*"))  # no leftover .part
    # a stored fingerprint is honoured silently, a different one is refused before login
    SftpTransport(sftp_cfg(srv, host_key=pinned[0]), PASSWORD, pytest.fail).close()
    with pytest.raises(TransportError, match="host_key_mismatch"):
        SftpTransport(sftp_cfg(srv, host_key="SHA256:other"), PASSWORD, pytest.fail)


def test_sftp_bad_password_and_unreachable(sftp: tuple[SftpServer, Path]) -> None:
    srv, _ = sftp
    with pytest.raises(TransportError, match="auth_failed"):
        SftpTransport(sftp_cfg(srv), "wrong", lambda fp: None)
    with pytest.raises(TransportError, match="connect_failed"):
        SftpTransport(sftp_cfg(srv, port=1), PASSWORD, lambda fp: None)


def test_sftp_target_pins_via_test_endpoint(
    app_client: TestClient, sftp: tuple[SftpServer, Path]
) -> None:
    srv, _ = sftp
    body = {"kind": "sftp", "name": "s", "config": sftp_cfg(srv), "secret": PASSWORD}
    tid = app_client.post("/api/targets", json=body).json()["id"]
    r = app_client.post(f"/api/targets/{tid}/test").json()
    assert r == {"ok": True, "error": None}
    assert app_client.get("/api/targets").json()[0]["config"]["host_key"] == fingerprint(srv.key)
    # editing without touching host/port keeps the pin; another server must not match it
    app_client.patch(f"/api/targets/{tid}", json={"config": sftp_cfg(srv, path="x")})
    assert app_client.get("/api/targets").json()[0]["config"]["host_key"] == fingerprint(srv.key)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        t = s.get(ExportTarget, tid)
        assert t is not None
        t.config = t.config | {"host_key": "SHA256:someone-else"}  # as if the server changed key
    r = app_client.post(f"/api/targets/{tid}/test").json()
    assert r["ok"] is False and r["error"] == "host_key_mismatch"


# --- FTP -----------------------------------------------------------------------------------


@pytest.fixture
def ftpd(tmp_path: Path) -> Iterator[tuple[int, Path]]:
    home = tmp_path / "ftp-home"
    home.mkdir()
    auth = DummyAuthorizer()
    auth.add_user("u", "pw", str(home), perm="elradfmw")
    handler = type("H", (FTPHandler,), {"authorizer": auth})
    server = ThreadedFTPServer(("127.0.0.1", 0), handler)
    threading.Thread(
        target=server.serve_forever, kwargs={"handle_exit": False}, daemon=True
    ).start()
    yield server.address[1], home
    server.close_all()


def test_ftp_upload_and_errors(ftpd: tuple[int, Path], tmp_path: Path) -> None:
    port, home = ftpd
    cfg = {
        "host": "127.0.0.1",
        "port": port,
        "username": "u",
        "path": "a/b",
        "tls": False,
        "tls_verify": True,
    }
    src = tmp_path / "a.jpg"
    src.write_bytes(b"y" * 3000)
    with FtpTransport(cfg, "pw") as t:
        assert not t.exists("a.jpg")
        t.put(src, "a.jpg")
        assert t.exists("a.jpg")
    assert (home / "a/b/a.jpg").read_bytes() == b"y" * 3000
    assert not list((home / "a/b").glob(".*"))
    with pytest.raises(TransportError, match="auth_failed"):
        FtpTransport(cfg, "nope")
    with pytest.raises(TransportError, match="connect_failed"):
        FtpTransport(cfg | {"port": 1}, "pw")


# --- SMB (smbclient faked over a temp dir: no SMB server in the test environment) ----------


class FakeSmb:
    """The smbclient calls SmbTransport uses, backed by a local directory."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.sessions: list[dict[str, object]] = []
        self.path = self

    def real(self, unc: str) -> Path:
        host, _, rest = unc.lstrip("\\").partition("\\")
        assert host == "nas"
        return self.root / rest.replace("\\", "/")

    def register_session(self, host: str, **kw: object) -> None:
        if kw["password"] != "pw":
            raise smbprotocol.exceptions.LogonFailure()
        self.sessions.append(kw)

    def makedirs(self, p: str, exist_ok: bool = False) -> None:
        self.real(p).mkdir(parents=True, exist_ok=exist_ok)

    def exists(self, p: str) -> bool:
        return self.real(p).exists()

    def open_file(self, p: str, mode: str) -> object:
        return self.real(p).open(mode)

    def stat(self, p: str) -> os.stat_result:
        return self.real(p).stat()

    def replace(self, a: str, b: str) -> None:
        self.real(a).replace(self.real(b))

    def remove(self, p: str) -> None:
        self.real(p).unlink()

    def delete_session(self, host: str) -> None:
        pass


@pytest.fixture
def smb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    share = tmp_path / "smb"
    (share / "photos").mkdir(parents=True)
    monkeypatch.setattr(transports, "smbclient", FakeSmb(share))
    return share


SMB_CFG = {"host": "nas", "share": "photos", "username": "u", "path": "in\\box"}


def test_smb_upload_and_errors(smb: Path, tmp_path: Path) -> None:
    src = tmp_path / "a.jpg"
    src.write_bytes(b"z" * 4000)
    with SmbTransport(SMB_CFG, "pw") as t:
        assert not t.exists("a.jpg")
        t.put(src, "a.jpg")
        assert t.exists("a.jpg")
    assert (smb / "photos/in/box/a.jpg").read_bytes() == b"z" * 4000
    assert not list((smb / "photos/in/box").glob(".*"))
    with pytest.raises(TransportError, match="auth_failed"):
        SmbTransport(SMB_CFG, "bad")


def test_smb_config_rejects_dotdot_and_hides_nothing(app_client: TestClient) -> None:
    for path in ("../x", "a\\..\\b"):
        body = {"kind": "smb", "name": "n", "config": SMB_CFG | {"path": path}}
        assert app_client.post("/api/targets", json=body).status_code == 422


def test_smb_export_end_to_end(
    app_client: TestClient, smb: Path, root: Path, data_dir: Path
) -> None:
    pid = add_photo(app_client, data_dir)
    body = {"kind": "smb", "name": "n", "config": SMB_CFG, "secret": "pw"}
    tid = app_client.post("/api/targets", json=body).json()["id"]
    assert app_client.post(f"/api/targets/{tid}/test").json()["ok"] is True
    run(app_client, data_dir, [pid], tid)
    assert (smb / "photos/in/box/1975-06-01_Izmir_Konak_001.jpg").exists()


# --- Immich (httpx MockTransport) ----------------------------------------------------------

IMMICH = {"url": "http://immich.test/", "tls_verify": True}


class FakeImmich:
    def __init__(self, status: int = 201, body: dict[str, str] | None = None) -> None:
        self.uploads: list[httpx.Request] = []
        self.status, self.body = status, body or {"id": "asset-1", "status": "created"}

    def handler(self, req: httpx.Request) -> httpx.Response:
        if req.headers.get("x-api-key") != "key-1":
            return httpx.Response(401, json={"message": "no"})
        if req.url.path == "/api/users/me":
            return httpx.Response(200, json={"id": "u"})
        assert req.url.path == "/api/assets" and req.method == "POST"
        self.uploads.append(req)
        return httpx.Response(self.status, json=self.body)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


def test_immich_upload_sends_key_date_and_ids(tmp_path: Path) -> None:
    fake = FakeImmich()
    src = tmp_path / "a.jpg"
    src.write_bytes(b"\xff\xd8x")
    with ImmichTransport(IMMICH, "key-1", fake.client()) as t:
        ref = t.put(src, "a.jpg", created="1975-06-01T00:00:00+00:00", ident="photo-9")
    assert ref == "asset-1"
    body = fake.uploads[0].content
    for needle in (
        b'name="deviceAssetId"\r\n\r\nphoto-9',
        b"1975-06-01T00:00:00+00:00",
        b'name="assetData"',
    ):
        assert needle in body
    assert fake.uploads[0].headers["content-type"].startswith("multipart/form-data")


def test_immich_duplicate_counts_as_done_and_errors_are_codes(tmp_path: Path) -> None:
    src = tmp_path / "a.jpg"
    src.write_bytes(b"x")
    dup = FakeImmich(200, {"id": "asset-0", "status": "duplicate"})
    assert ImmichTransport(IMMICH, "key-1", dup.client()).put(src, "a.jpg") == "asset-0"
    with pytest.raises(TransportError, match="auth_failed"):
        ImmichTransport(IMMICH, "wrong", FakeImmich().client())
    with pytest.raises(TransportError, match="upload_failed"):
        ImmichTransport(IMMICH, "key-1", FakeImmich(500).client()).put(src, "a.jpg")


def test_immich_export_end_to_end(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeImmich()
    real = httpx.Client
    monkeypatch.setattr(
        transports.httpx,
        "Client",
        lambda **kw: real(transport=httpx.MockTransport(fake.handler)),
    )
    pid = add_photo(app_client, data_dir)
    body = {
        "kind": "immich",
        "name": "i",
        "config": {"url": "http://immich.test"},
        "secret": "key-1",
    }
    tid = app_client.post("/api/targets", json=body).json()["id"]
    assert app_client.post(f"/api/targets/{tid}/test").json()["ok"] is True
    run(app_client, data_dir, [pid], tid)
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        e = s.query(Export).one()
        assert (e.status, e.remote_ref) == ("done", "asset-1")
    assert b"1975-06-01T00:00:00+00:00" in fake.uploads[0].content
    assert (
        app_client.post("/api/targets", json=body | {"config": {"url": "ftp://x"}}).status_code
        == 422
    )


# --- a stored secret cannot be redirected --------------------------------------------------


def make(
    client: TestClient, kind: str, config: dict[str, object], secret: str | None = "pw"
) -> str:
    body = {"kind": kind, "name": "n", "config": config, "secret": secret}
    r = client.post("/api/targets", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


@pytest.mark.parametrize(
    ("kind", "config", "change"),
    [
        ("ftp", {"host": "a", "username": "u"}, {"host": "evil"}),
        ("ftp", {"host": "a", "username": "u"}, {"port": 2121}),
        ("ftp", {"host": "a", "username": "u"}, {"username": "other"}),
        ("ftp", {"host": "a", "username": "u"}, {"tls": True}),
        ("ftp", {"host": "a", "username": "u", "tls": True}, {"tls_verify": False}),
        ("sftp", {"host": "a", "username": "u"}, {"host": "evil"}),
        ("smb", SMB_CFG, {"host": "evil"}),
        ("smb", SMB_CFG, {"share": "other"}),
        ("smb", SMB_CFG, {"path": "elsewhere"}),
        ("immich", {"url": "http://good"}, {"url": "http://evil"}),
        ("immich", {"url": "http://good"}, {"tls_verify": False}),
    ],
)
def test_changing_the_endpoint_needs_the_secret_again(
    app_client: TestClient, kind: str, config: dict[str, object], change: dict[str, object]
) -> None:
    tid = make(app_client, kind, config)
    new = config | change
    r = app_client.patch(f"/api/targets/{tid}", json={"config": new})
    assert r.status_code == 422 and r.json()["detail"] == "secret_required"
    assert app_client.get("/api/targets").json()[0]["config"].get("host") == config.get("host")
    ok = app_client.patch(
        f"/api/targets/{tid}",
        json={"config": new, "secret": "new-pw"},  # leak-scan: allow (test-only fake)
    )  # leak-scan: allow (test-only fake)
    assert ok.status_code == 200 and ok.json()["has_secret"] is True


def test_harmless_edits_keep_the_secret_and_pin(app_client: TestClient) -> None:
    cfg = {"host": "a", "username": "u", "path": "x"}
    tid = make(app_client, "sftp", cfg)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        t = s.get(ExportTarget, tid)
        assert t is not None
        t.config = t.config | {"host_key": "SHA256:abc"}
    r = app_client.patch(
        f"/api/targets/{tid}", json={"name": "renamed", "config": cfg | {"path": "y"}}
    )
    assert r.status_code == 200 and r.json()["config"]["host_key"] == "SHA256:abc"
    assert r.json()["config"]["path"] == "y" and r.json()["has_secret"] is True


def test_repinning_the_host_key_needs_the_secret_again(app_client: TestClient) -> None:
    cfg = {"host": "a", "username": "u"}
    tid = make(app_client, "sftp", cfg)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        t = s.get(ExportTarget, tid)
        assert t is not None
        t.config = t.config | {"host_key": "SHA256:abc"}
    r = app_client.patch(f"/api/targets/{tid}", json={"config": cfg | {"host_key": None}})
    assert r.status_code == 422 and r.json()["detail"] == "secret_required"


def test_host_change_resets_the_pin_even_with_a_new_secret(app_client: TestClient) -> None:
    cfg = {"host": "a", "username": "u"}
    tid = make(app_client, "sftp", cfg)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        t = s.get(ExportTarget, tid)
        assert t is not None
        t.config = t.config | {"host_key": "SHA256:abc"}
    r = app_client.patch(
        f"/api/targets/{tid}",
        json={"config": cfg | {"host": "b", "host_key": "SHA256:abc"}, "secret": "n"},
    )
    assert r.status_code == 200 and r.json()["config"]["host_key"] is None


def test_targets_without_a_secret_can_be_repointed(app_client: TestClient) -> None:
    tid = make(app_client, "ftp", {"host": "a", "username": "u"}, secret=None)
    r = app_client.patch(f"/api/targets/{tid}", json={"config": {"host": "b", "username": "u"}})
    assert r.status_code == 200


def test_candidates_list_ready_before_exported(
    app_client: TestClient, data_dir: Path, root: Path
) -> None:
    ready = add_photo(app_client, data_dir)
    done = add_photo(app_client, data_dir)
    review = add_photo(app_client, data_dir)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        for pid, status in ((done, "exported"), (review, "review")):
            photo = s.get(Photo, pid)
            assert photo is not None
            photo.status = status
    got = app_client.get("/api/exports/candidates").json()
    assert [c["id"] for c in got] == [ready, done]


# --- review round 2 ------------------------------------------------------------------------


def test_exports_filter_by_job(app_client: TestClient, data_dir: Path, root: Path) -> None:
    tid = folder_target(app_client)
    a, b = add_photo(app_client, data_dir), add_photo(app_client, data_dir)
    first = app_client.post("/api/exports", json={"photo_ids": [a], "target_id": tid}).json()
    app_client.post("/api/exports", json={"photo_ids": [b], "target_id": tid})
    got = app_client.get("/api/exports", params={"job_id": first["job_id"]}).json()["items"]
    assert [e["photo_id"] for e in got] == [a]
    assert app_client.get("/api/exports", params={"job_id": "nope"}).status_code == 404


def test_bad_templates_fall_back_to_the_default() -> None:
    p = Photo(index=0, date_kind="year", date_from="1975-01-01", place_name="Bursa")
    for bad in ("{date.__class__}", "{date:>999999999}", "{date!r}", "{x}", "{", "{0}", "{seq[0]}"):
        assert filename(bad, p) == "1975_Bursa_001", bad


def test_unreadable_secret_has_its_own_code(app_client: TestClient) -> None:
    tid = make(app_client, "ftp", {"host": "a", "username": "u"})
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        t = s.get(ExportTarget, tid)
        assert t is not None
        t.secret = vault.seal(b"x" * 32, "pw")  # sealed by another secret.key
    r = app_client.post(f"/api/targets/{tid}/test").json()
    assert r["ok"] is False and r["error"] == "secret_unreadable"


def test_resending_overwrites_its_own_suffixed_name(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    pid = add_photo(app_client, data_dir)
    tid = folder_target(app_client)
    for _ in range(3):
        run(app_client, data_dir, [pid], tid)
    assert len(list((root / "inbox").iterdir())) == 2  # base name + the photo's suffixed name
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert s.query(ExportHash).count() == 1


def test_retry_after_a_failed_master_does_not_send_a_second_jpeg(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    pid = add_photo(app_client, data_dir)
    tid = folder_target(app_client)
    (data_dir / "r" / "m.tif").rename(data_dir / "r" / "m.bak")
    job = run(app_client, data_dir, [pid], tid, include_master=True)
    assert len(list((root / "inbox").iterdir())) == 1  # the JPEG landed, the master failed
    (data_dir / "r" / "m.bak").rename(data_dir / "r" / "m.tif")
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        payload = s.get(Job, job).payload  # type: ignore[union-attr]
    run_export(payload)
    assert sorted(p.name for p in (root / "inbox").iterdir()) == [
        "1975-06-01_Izmir_Konak_001-master.tif",
        "1975-06-01_Izmir_Konak_001.jpg",
    ]


def test_secrets_never_reach_the_log(
    app_client: TestClient, root: Path, data_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    pid = add_photo(app_client, data_dir)
    tid = make(app_client, "ftp", {"host": "127.0.0.1", "port": 1, "username": "u"}, "zz-s3cret")
    run(app_client, data_dir, [pid], tid)
    app_client.post(f"/api/targets/{tid}/test")
    assert "zz-s3cret" not in caplog.text and caplog.records  # it did log, just not the secret


def test_immich_scoped_key_may_get_403_on_the_probe(tmp_path: Path) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/users/me":
            return httpx.Response(403, json={})
        return httpx.Response(201, json={"id": "a1", "status": "created"})

    src = tmp_path / "a.jpg"
    src.write_bytes(b"x")
    http = httpx.Client(transport=httpx.MockTransport(handler))
    assert ImmichTransport(IMMICH, "key-1", http).put(src, "a.jpg") == "a1"


def test_smb_config_has_no_port(app_client: TestClient) -> None:
    body = {"kind": "smb", "name": "n", "config": SMB_CFG | {"port": 4450}}
    assert app_client.post("/api/targets", json=body).status_code == 422


# --- FTPS: real TLS against pyftpdlib -----------------------------------------------------


@pytest.fixture
def ftpsd(tmp_path: Path) -> Iterator[tuple[int, Path]]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "cert.pem"
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + cert.public_bytes(serialization.Encoding.PEM)
    )
    home = tmp_path / "ftps-home"
    home.mkdir()
    auth = DummyAuthorizer()
    auth.add_user("u", "pw", str(home), perm="elradfmw")
    handler = type(
        "H",
        (TLS_FTPHandler,),
        {
            "authorizer": auth,
            "certfile": str(pem),
            "tls_control_required": True,
            "tls_data_required": True,
        },
    )
    server = ThreadedFTPServer(("127.0.0.1", 0), handler)
    threading.Thread(
        target=server.serve_forever, kwargs={"handle_exit": False}, daemon=True
    ).start()
    yield server.address[1], home
    server.close_all()


def test_ftps_upload_reuses_the_tls_session(
    ftpsd: tuple[int, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    port, home = ftpsd
    cfg = {"host": "127.0.0.1", "port": port, "username": "u", "path": "x", "tls": True}
    src = tmp_path / "a.jpg"
    src.write_bytes(b"s" * 5000)
    with pytest.raises(TransportError):  # a self-signed certificate is refused by default
        FtpTransport(cfg | {"tls_verify": True}, "pw")
    reused: list[bool] = []
    orig = transports.ReuseTLS.ntransfercmd

    def spy(self: transports.ReuseTLS, *a: object, **k: object) -> tuple[object, int | None]:
        conn, size = orig(self, *a, **k)  # type: ignore[arg-type]
        reused.append(conn.session_reused)  # type: ignore[attr-defined]
        return conn, size

    monkeypatch.setattr(transports.ReuseTLS, "ntransfercmd", spy)
    with FtpTransport(cfg | {"tls_verify": False}, "pw") as t:
        t.put(src, "a.jpg")
        assert t.exists("a.jpg")
    assert (home / "x/a.jpg").read_bytes() == b"s" * 5000
    assert reused and all(reused)


# --- targets cannot reach the always-bad destinations -------------------------------------

BAD = "169.254.169.254"  # cloud metadata  # leak-scan: allow


@pytest.mark.parametrize("addr", [BAD, "100.64.0.1", "fd00:ec2::254", "::ffff:169.254.169.254"])
def test_save_time_refuses_blocked_hosts(app_client: TestClient, addr: str) -> None:
    for kind, cfg in (
        ("ftp", {"host": addr, "username": "u"}),
        ("sftp", {"host": addr, "username": "u"}),
        ("smb", {"host": addr, "share": "s", "username": "u"}),
        ("immich", {"url": f"http://[{addr}]/"}),
    ):
        body = {"kind": kind, "name": "n", "config": cfg, "secret": "pw"}
        r = app_client.post("/api/targets", json=body)
        assert (r.status_code, r.json()["detail"]) == (422, "invalid_config"), kind
    # an unresolvable name is saved (the network may be down); a LAN address is fine
    make(app_client, "ftp", {"host": "gone.test", "username": "u"})
    make(app_client, "ftp", {"host": "192.168.1.20", "username": "u"})  # leak-scan: allow


def test_transports_refuse_blocked_addresses_before_connecting(
    smb: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(socket, "create_connection", pytest.fail)
    monkeypatch.setattr(ftplib.FTP, "connect", pytest.fail)
    cfg = {"host": BAD, "port": 22, "username": "u", "tls": False, "tls_verify": True}
    with pytest.raises(TransportError, match="invalid_config"):
        SftpTransport(cfg, "pw", pytest.fail)
    with pytest.raises(TransportError, match="invalid_config"):
        FtpTransport(cfg, "pw")
    with pytest.raises(TransportError, match="invalid_config"):
        SmbTransport(SMB_CFG | {"host": BAD}, "pw")
    with pytest.raises(TransportError, match="invalid_config"):
        ImmichTransport(
            {"url": f"http://{BAD}/", "tls_verify": True}, "key-1", FakeImmich().client()
        )
    monkeypatch.setattr(outbound, "_resolve", lambda host: [PUBLIC, BAD])  # one bad answer
    with pytest.raises(TransportError, match="invalid_config"):
        FtpTransport(cfg | {"host": "mixed.test"}, "pw")


def test_ftp_connects_to_the_checked_address_and_keeps_the_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[object] = []
    monkeypatch.setattr(outbound, "_resolve", lambda host: [PUBLIC])
    monkeypatch.setattr(ftplib.FTP, "connect", lambda self, host, port: seen.append((host, port)))
    monkeypatch.setattr(ftplib.FTP, "login", lambda self, *a: seen.append(self.host))
    monkeypatch.setattr(ftplib.FTP, "cwd", lambda self, p: seen.append("cwd"))
    monkeypatch.setattr(ftplib.FTP, "voidcmd", lambda self, c: seen.append(c))
    cfg = {"host": "nas.test", "port": 21, "username": "u", "tls": False, "tls_verify": True}
    FtpTransport(cfg, "pw")
    assert seen[:2] == [(PUBLIC, 21), "nas.test"]  # connect by IP, TLS name stays the host


def test_immich_is_pinned_and_redirects_are_not_followed(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        return httpx.Response(302, headers={"Location": f"http://{BAD}/latest"})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    src = tmp_path / "a.jpg"
    src.write_bytes(b"x")
    t = ImmichTransport({"url": "http://immich.test:2283/pre/", "tls_verify": True}, "k", http)
    with pytest.raises(TransportError, match="upload_failed"):
        t.put(src, "a.jpg")
    assert {str(c.url.host) for c in calls} == {PUBLIC}  # the name was never connected to
    assert calls[0].headers["host"] == "immich.test:2283"
    assert calls[1].url.path == "/pre/api/assets"


def test_loopback_targets_are_refused(
    app_client: TestClient,
    dns: Callable[..., bool],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(outbound, "_blocked", dns)  # the real check, without the test allowance
    monkeypatch.setattr(socket, "create_connection", pytest.fail)
    cfg = {"port": 22, "username": "u", "tls": False, "tls_verify": True}
    for host in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
        body = {"kind": "ftp", "name": "n", "config": {"host": host, "username": "u"}}
        assert app_client.post("/api/targets", json=body).status_code == 422
        with pytest.raises(TransportError, match="invalid_config"):
            SftpTransport(cfg | {"host": host}, "pw", pytest.fail)
        with pytest.raises(TransportError, match="invalid_config"):
            FtpTransport(cfg | {"host": host}, "pw")


@pytest.mark.parametrize("host", ["10.1.2.3", "fd12::7", "93.184.216.34"])  # leak-scan: allow
def test_lan_ula_and_public_targets_connect(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    seen: list[str] = []
    monkeypatch.setattr(ftplib.FTP, "connect", lambda self, h, port: seen.append(h))
    monkeypatch.setattr(ftplib.FTP, "login", lambda self, *a: None)
    monkeypatch.setattr(ftplib.FTP, "voidcmd", lambda self, c: "")
    cfg = {"host": host, "port": 21, "username": "u", "tls": False, "tls_verify": True}
    FtpTransport(cfg, "pw")
    assert seen == [host]


def test_dual_stack_host_tries_the_next_checked_address(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    v6 = "2606:4700::1111"
    monkeypatch.setattr(outbound, "_resolve", lambda host: [v6, PUBLIC])
    tried: list[str] = []

    def connect(self: ftplib.FTP, host: str, port: int) -> None:
        tried.append(host)
        if host == v6:
            raise OSError("unreachable")

    monkeypatch.setattr(ftplib.FTP, "connect", connect)
    monkeypatch.setattr(ftplib.FTP, "login", lambda self, *a: None)
    monkeypatch.setattr(ftplib.FTP, "voidcmd", lambda self, c: "")
    cfg = {"host": "nas.test", "port": 21, "username": "u", "tls": False, "tls_verify": True}
    FtpTransport(cfg, "pw")
    assert tried == [v6, PUBLIC]

    hosts: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        hosts.append(req.url.host)
        if req.url.host == v6:
            raise httpx.ConnectError("unreachable")
        return httpx.Response(201, json={"id": "a1"})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    src = tmp_path / "a.jpg"
    src.write_bytes(b"x")
    t = ImmichTransport({"url": "http://nas.test/", "tls_verify": True}, "k", http)
    assert t.put(src, "a.jpg") == "a1"
    assert hosts == [v6, PUBLIC, PUBLIC]  # the address that connected stays pinned


# --- export root ---------------------------------------------------------------------------


def test_missing_export_root_has_its_own_code(
    app_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMMASCAN_EXPORT_ROOT", str(tmp_path / "not-mounted"))
    assert app_client.get("/api/targets/folder-root").json() == {
        "ok": False,
        "error": "export_root_missing",
    }
    tid = folder_target(app_client)  # saving never fails on it
    r = app_client.post(f"/api/targets/{tid}/test").json()
    assert r == {"ok": False, "error": "export_root_missing"}
    assert not (tmp_path / "not-mounted").exists()  # nothing was created in its place


def test_mounted_export_root_is_ok(app_client: TestClient, root: Path) -> None:
    assert app_client.get("/api/targets/folder-root").json() == {"ok": True, "error": None}
    root.chmod(0o500)
    try:
        r = app_client.get("/api/targets/folder-root").json()
        assert r["error"] == "folder_not_writable" or os.geteuid() == 0
    finally:
        root.chmod(0o700)


# --- SFTP keys -----------------------------------------------------------------------------


PHRASE = "pass-phrase"  # leak-scan: allow (test-only fake)


def ssh_key(passphrase: str | None = None, kind: str = "ed25519") -> tuple[str, bytes]:
    """A fresh private key as text (OpenSSH format; classic PEM for RSA) and its public blob.
    Made at run time: no key is ever committed."""
    priv: ed25519.Ed25519PrivateKey | rsa.RSAPrivateKey = (
        ed25519.Ed25519PrivateKey.generate()
        if kind == "ed25519"
        else rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    enc: serialization.KeySerializationEncryption = (
        serialization.BestAvailableEncryption(passphrase.encode())
        if passphrase
        else serialization.NoEncryption()
    )
    fmt = (
        serialization.PrivateFormat.OpenSSH
        if kind == "ed25519"
        else serialization.PrivateFormat.TraditionalOpenSSL
    )
    text = priv.private_bytes(serialization.Encoding.PEM, fmt, enc).decode()
    public = priv.public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
    )
    return text, base64.b64decode(public.split()[1])


def test_load_key_codes() -> None:
    plain, _ = ssh_key()
    locked, _ = ssh_key(PHRASE)
    pem, _ = ssh_key(kind="rsa")
    assert load_key(plain, None) and load_key(pem, None)
    assert load_key(plain.replace("\n", "\r\n"), None)  # pasted from a Windows editor
    assert load_key(locked, PHRASE)
    for text in (plain, pem):  # a passphrase for a plain key is a mix-up, not ignored
        with pytest.raises(TransportError, match="key_not_encrypted"):
            load_key(text, "not needed")
    with pytest.raises(TransportError, match="key_passphrase_required"):
        load_key(locked, None)
    for text, pw in ((locked, "wrong"), ("not a key", None), (plain[:200], None)):
        with pytest.raises(TransportError, match="key_invalid"):
            load_key(text, pw)


@pytest.fixture
def keyed(tmp_path: Path) -> Iterator[tuple[SftpServer, Path, str]]:
    """An SFTP server that lets in one passphrase-protected key."""
    text, blob = ssh_key(PHRASE)
    srv_root = tmp_path / "sftp-root"
    srv_root.mkdir()
    srv = SftpServer(srv_root, authorized=blob)
    yield srv, srv_root, text
    srv.close()


def test_sftp_key_login(keyed: tuple[SftpServer, Path, str], tmp_path: Path) -> None:
    srv, srv_root, text = keyed
    src = tmp_path / "a.jpg"
    src.write_bytes(b"k" * 300)
    with SftpTransport(sftp_cfg(srv), PHRASE, lambda fp: None, text) as t:
        t.put(src, "a.jpg")
    assert (srv_root / "in/box/a.jpg").read_bytes() == b"k" * 300
    other, _ = ssh_key()
    with pytest.raises(TransportError, match="auth_failed"):
        SftpTransport(sftp_cfg(srv), None, lambda fp: None, other)
    with pytest.raises(TransportError, match="key_invalid"):  # checked before any connect
        SftpTransport(sftp_cfg(srv, port=1), "wrong", pytest.fail, text)


def test_sftp_key_target_is_write_only(
    app_client: TestClient, keyed: tuple[SftpServer, Path, str]
) -> None:
    srv, _, text = keyed
    body = {"kind": "sftp", "name": "k", "config": sftp_cfg(srv), "private_key": text}
    r = app_client.post("/api/targets", json=body)
    assert r.status_code == 422 and r.json()["detail"] == "key_passphrase_required"
    assert "PRIVATE KEY" not in r.text
    r = app_client.post("/api/targets", json=body | {"secret": "wrong"})
    assert r.status_code == 422 and r.json()["detail"] == "key_invalid"
    r = app_client.post("/api/targets", json=body | {"secret": PHRASE})
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    assert r.json()["has_key"] is True and r.json()["has_secret"] is True
    assert "PRIVATE KEY" not in r.text and PHRASE not in r.text
    listed = app_client.get("/api/targets").text
    assert "PRIVATE KEY" not in listed and PHRASE not in listed
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        t = s.get(ExportTarget, tid)
        assert t is not None and t.private_key and b"PRIVATE" not in t.private_key
    assert app_client.post(f"/api/targets/{tid}/test").json() == {"ok": True, "error": None}
    # a new passphrase must open the stored key
    r = app_client.patch(f"/api/targets/{tid}", json={"secret": "nope"})
    assert r.status_code == 422 and r.json()["detail"] == "key_invalid"
    # another server needs the key itself again: its passphrase alone is not enough
    moved = {"config": sftp_cfg(srv, host="nas")}
    r = app_client.patch(f"/api/targets/{tid}", json=moved | {"secret": PHRASE})
    assert r.status_code == 422 and r.json()["detail"] == "secret_required"
    plain, _ = ssh_key()
    r = app_client.patch(f"/api/targets/{tid}", json={"private_key": plain, "secret": "x"})
    assert r.status_code == 422 and r.json()["detail"] == "key_not_encrypted"
    r = app_client.patch(f"/api/targets/{tid}", json={"private_key": plain})
    assert r.status_code == 200 and r.json()["has_secret"] is False  # the passphrase went with it
    r = app_client.patch(f"/api/targets/{tid}", json={"config": sftp_cfg(srv, host="nas")})
    assert r.status_code == 422 and r.json()["detail"] == "secret_required"


def test_a_key_is_for_sftp_only(app_client: TestClient) -> None:
    text, _ = ssh_key()
    body = {"kind": "ftp", "name": "f", "config": {"host": "a"}, "private_key": text}
    r = app_client.post("/api/targets", json=body)
    assert r.status_code == 422 and r.json()["detail"] == "invalid_config"


def test_keys_never_reach_the_log(
    app_client: TestClient,
    root: Path,
    data_dir: Path,
    keyed: tuple[SftpServer, Path, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    srv, _, text = keyed
    caplog.set_level(logging.DEBUG)
    pid = add_photo(app_client, data_dir)
    body = {"kind": "sftp", "name": "k", "config": sftp_cfg(srv, port=1)}
    tid = app_client.post(
        "/api/targets", json=body | {"private_key": text, "secret": PHRASE}
    ).json()["id"]
    run(app_client, data_dir, [pid], tid)
    app_client.post(f"/api/targets/{tid}/test")
    assert caplog.records and PHRASE not in caplog.text
    assert "PRIVATE KEY" not in caplog.text and text.splitlines()[1] not in caplog.text


# --- targets declared in the environment ---------------------------------------------------


def declare(env: dict[str, str], ident: str, kind: str, config: dict[str, object]) -> None:
    env[f"IMMASCAN_TARGET_{ident}"] = json.dumps(
        {"kind": kind, "name": ident.lower(), "config": config}
    )


def provisioned(client: TestClient) -> dict[str, dict[str, object]]:
    return {t["name"]: t for t in client.get("/api/targets").json() if t["provisioned"]}


def test_declared_target_is_sealed_and_read_only(app_client: TestClient, tmp_path: Path) -> None:
    engine, key = app_client.app.state.engine, app_client.app.state.secret_key  # type: ignore[attr-defined]
    (tmp_path / "pw").write_text("s3cret from file\n")  # leak-scan: allow (test-only fake)
    env: dict[str, str] = {"IMMASCAN_TARGET_NAS_SECRET_FILE": str(tmp_path / "pw")}
    declare(env, "NAS", "ftp", {"host": "nas", "username": "u"})
    provision(engine, key, env)
    nas = provisioned(app_client)["nas"]
    assert nas["has_secret"] is True and nas["has_key"] is False
    assert "s3cret" not in app_client.get("/api/targets").text
    with Session(engine) as s:
        row = s.get(ExportTarget, nas["id"])
        assert row is not None and row.secret is not None and b"s3cret" not in row.secret
        assert vault.unseal(key, row.secret) == "s3cret from file"  # one trailing newline gone
    for r in (
        app_client.patch(f"/api/targets/{nas['id']}", json={"config": {"host": "evil.test"}}),
        app_client.patch(f"/api/targets/{nas['id']}", json={"name": "x"}),
        app_client.delete(f"/api/targets/{nas['id']}"),
    ):
        assert r.status_code == 409 and r.json()["detail"] == "target_provisioned"
    # the next start updates the same row; once the variable is gone it is an ordinary target
    declare(env, "NAS", "ftp", {"host": "nas", "username": "v"})
    provision(engine, key, env)
    assert provisioned(app_client)["nas"]["id"] == nas["id"]
    assert provisioned(app_client)["nas"]["config"]["username"] == "v"
    provision(engine, key, {})
    assert provisioned(app_client) == {}
    assert app_client.patch(f"/api/targets/{nas['id']}", json={"name": "x"}).status_code == 200


def test_declared_sftp_key_target_connects_and_keeps_its_pin(
    app_client: TestClient, keyed: tuple[SftpServer, Path, str], tmp_path: Path
) -> None:
    srv, _, text = keyed
    engine, key = app_client.app.state.engine, app_client.app.state.secret_key  # type: ignore[attr-defined]
    (tmp_path / "id").write_text(text)
    (tmp_path / "phrase").write_text(PHRASE)
    env = {
        "IMMASCAN_TARGET_BOX_KEY_FILE": str(tmp_path / "id"),
        "IMMASCAN_TARGET_BOX_SECRET_FILE": str(tmp_path / "phrase"),
    }
    declare(env, "BOX", "sftp", sftp_cfg(srv))
    provision(engine, key, env)
    box = provisioned(app_client)["box"]
    assert box["has_key"] is True
    assert app_client.post(f"/api/targets/{box['id']}/test").json() == {"ok": True, "error": None}
    provision(engine, key, env)  # a restart keeps the pin of the same server
    assert provisioned(app_client)["box"]["config"]["host_key"] == fingerprint(srv.key)


def test_bad_declarations_are_skipped_by_id_and_code(
    app_client: TestClient, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine, key = app_client.app.state.engine, app_client.app.state.secret_key  # type: ignore[attr-defined]
    caplog.set_level(logging.DEBUG)
    (tmp_path / "pw").write_text("zz-file-s3cret")  # leak-scan: allow (test-only fake)
    env = {
        "IMMASCAN_TARGET_JSON": "{not json zz-file-s3cret",
        "IMMASCAN_TARGET_INLINE": json.dumps(
            {
                "kind": "ftp",
                "name": "i",
                "config": {"host": "a"},
                "secret": "zz-inline",  # leak-scan: allow (test-only fake)
            }
        ),
        "IMMASCAN_TARGET_GONE_SECRET_FILE": str(tmp_path / "missing"),
        "IMMASCAN_TARGET_KEYLESS_KEY_FILE": str(tmp_path / "pw"),
        "IMMASCAN_TARGET_TYPO_SECRET_FILE": str(tmp_path / "pw"),
    }
    declare(env, "GONE", "ftp", {"host": "a"})
    declare(env, "BAD", "ftp", {"port": 0})
    declare(env, "KEYLESS", "sftp", {"host": "a", "username": "u"})
    provision(engine, key, env)
    assert provisioned(app_client) == {}
    for ident, code in (
        ("JSON", "invalid_declaration"),
        ("INLINE", "invalid_declaration"),
        ("GONE", "secret_file_unreadable"),
        ("BAD", "invalid_config"),
        ("KEYLESS", "key_invalid"),
    ):
        assert f"export target {ident} from the environment skipped: {code}" in caplog.text
    assert "file variable without a target: IMMASCAN_TARGET_TYPO_SECRET_FILE" in caplog.text
    assert "zz-" not in caplog.text


@pytest.fixture
def env_folder(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "IMMASCAN_TARGET_SHELF",
        json.dumps({"kind": "folder", "name": "Shelf", "config": {"path": "shelf"}}),
    )


def test_declared_targets_are_synced_at_start(env_folder: None, app_client: TestClient) -> None:
    [t] = app_client.get("/api/targets").json()
    assert (t["name"], t["kind"], t["provisioned"]) == ("Shelf", "folder", True)


def test_a_password_target_can_move_to_a_key_in_one_edit(
    app_client: TestClient, keyed: tuple[SftpServer, Path, str]
) -> None:
    srv, _, text = keyed
    body = {
        "kind": "sftp",
        "name": "p",
        "config": sftp_cfg(srv, host="nas"),
        "secret": "old-pw",  # leak-scan: allow (test-only fake)
    }
    tid = app_client.post("/api/targets", json=body).json()["id"]
    edit = {"config": sftp_cfg(srv), "private_key": text, "secret": PHRASE}
    r = app_client.patch(f"/api/targets/{tid}", json=edit)
    assert r.status_code == 200 and r.json()["has_key"] is True
    assert app_client.post(f"/api/targets/{tid}/test").json() == {"ok": True, "error": None}


def test_unsupported_and_pkcs8_keys() -> None:
    plain, _ = ssh_key()
    # an OpenSSH key of a type cryptography does not know (like ed25519-sk): key_invalid, no 500
    lines = plain.strip().splitlines()
    blob = base64.b64decode("".join(lines[1:-1])).replace(b"ssh-ed25519", b"ssh-xx25519")
    alien = "\n".join([lines[0], base64.b64encode(blob).decode(), lines[-1]])
    with pytest.raises(TransportError, match="key_invalid"):
        load_key(alien, None)
    for priv in (ed25519.Ed25519PrivateKey.generate(), ec.generate_private_key(ec.SECP256R1())):
        pkcs8 = priv.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(PHRASE.encode()),
        ).decode()
        assert load_key(pkcs8, PHRASE)


def test_unsupported_key_is_422_not_500(app_client: TestClient) -> None:
    plain, _ = ssh_key()
    lines = plain.strip().splitlines()
    blob = base64.b64decode("".join(lines[1:-1])).replace(b"ssh-ed25519", b"ssh-xx25519")
    alien = "\n".join([lines[0], base64.b64encode(blob).decode(), lines[-1]])
    body = {"kind": "sftp", "name": "s", "config": {"host": "nas", "username": "u"}}
    r = app_client.post("/api/targets", json=body | {"private_key": alien})
    assert r.status_code == 422 and r.json()["detail"] == "key_invalid"


def test_one_failing_declaration_never_stops_the_start(
    app_client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from immascan_api import exports

    engine, key = app_client.app.state.engine, app_client.app.state.secret_key  # type: ignore[attr-defined]
    real = exports._declared

    def boom(ident: str, env: object) -> object:
        if ident == "A":
            raise RuntimeError("zz-secret-in-message")
        return real(ident, env)  # type: ignore[arg-type]

    monkeypatch.setattr(exports, "_declared", boom)
    env: dict[str, str] = {}
    declare(env, "A", "ftp", {"host": "nas"})
    declare(env, "B", "ftp", {"host": "nas"})
    provision(engine, key, env)
    assert set(provisioned(app_client)) == {"b"}
    assert "export target A from the environment skipped: RuntimeError" in caplog.text
    assert "zz-secret" not in caplog.text


def test_a_declared_host_key_repins(
    app_client: TestClient, keyed: tuple[SftpServer, Path, str], tmp_path: Path
) -> None:
    srv, _, text = keyed
    engine, key = app_client.app.state.engine, app_client.app.state.secret_key  # type: ignore[attr-defined]
    (tmp_path / "id").write_text(text)
    (tmp_path / "phrase").write_text(PHRASE)
    env = {
        "IMMASCAN_TARGET_BOX_KEY_FILE": str(tmp_path / "id"),
        "IMMASCAN_TARGET_BOX_SECRET_FILE": str(tmp_path / "phrase"),
    }
    declare(env, "BOX", "sftp", sftp_cfg(srv, host_key="SHA256:old-server"))
    provision(engine, key, env)
    tid = provisioned(app_client)["box"]["id"]
    assert app_client.post(f"/api/targets/{tid}/test").json()["error"] == "host_key_mismatch"
    declare(env, "BOX", "sftp", sftp_cfg(srv, host_key=fingerprint(srv.key)))  # the new key
    provision(engine, key, env)
    assert app_client.post(f"/api/targets/{tid}/test").json() == {"ok": True, "error": None}
