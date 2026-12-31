import base64
import contextlib
import datetime
import errno
import ftplib
import ipaddress
import json
import logging
import os
import shutil
import socket
import stat
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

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
from immascan_api import (
    cleanup,
    embeddings,
    exiftool,
    exports,
    jobs,
    metadata,
    outbound,
    restore,
    transports,
    vault,
)
from immascan_api.exports import filename, provision, run_export
from immascan_api.models import (
    Album,
    Export,
    ExportHash,
    ExportTarget,
    FaceSample,
    Job,
    JobStatus,
    KnownFile,
    OrientationLog,
    Person,
    Photo,
    PhotoFace,
    PhotoOriginal,
    Scan,
)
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


def sized_and_removed(t: transports.Transport, src: Path) -> None:
    """`t` can tell the size of a file and take it back."""
    assert t.size("b.jpg") is None
    t.put(src, "b.jpg")
    assert t.size("b.jpg") == src.stat().st_size
    t.remove("b.jpg")
    assert t.size("b.jpg") is None
    with pytest.raises(TransportError, match="upload_failed"):
        t.remove("b.jpg")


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
        sized_and_removed(t, src)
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
        sized_and_removed(t, src)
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
        sized_and_removed(t, src)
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


def test_an_immich_retry_uses_the_name_of_today(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, real = FakeImmich(500), httpx.Client
    monkeypatch.setattr(
        transports.httpx, "Client", lambda **_: real(transport=httpx.MockTransport(fake.handler))
    )
    pid = add_photo(app_client, data_dir)
    target = {"kind": "immich", "name": "i", "config": {"url": "http://immich.test"}}
    tid = app_client.post("/api/targets", json=target | {"secret": "key-1"}).json()["id"]
    job = run(app_client, data_dir, [pid], tid)
    app_client.patch(f"/api/photos/{pid}", json={"place": None})
    fake.status = 201
    run_export(payload(app_client, job))
    first, second = (r.content for r in fake.uploads)
    assert b"Izmir_Konak" in first and b"Izmir_Konak" not in second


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


def test_a_long_place_leaves_the_number_in_the_name() -> None:
    for place in ("a" * 200, "ş" * 200, "Çeşme, " * 40):
        p = Photo(index=41, date_kind="year", date_from="1975-01-01", place_name=place)
        for template in ("{date}_{place}_{seq}", "{place}-{place}-{seq}", "x" * 300 + "{seq}"):
            name = filename(template, p)
            assert name.endswith("042") and len(name.encode()) <= 120, name
    p.place_name = "Bursa"
    assert filename("{date}_{place}_{seq}", p) == "1975_Bursa_042"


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


def test_a_name_another_photo_took_is_never_overwritten(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    """Three photos want one name, and two of their ids end alike."""
    a, b, c = (add_photo(app_client, data_dir, id=i) for i in ("a-1", "b-111111", "c-111111"))
    tid = folder_target(app_client)
    seen: dict[str, bytes] = {}
    sizes = {a: 8, b: 16, c: 24}
    for pid in (a, b, c, b, c, a, a):
        pyvips.Image.black(sizes[pid], 8).write_to_file(str(data_dir / "r" / "p.jpg"))
        run(app_client, data_dir, [pid], tid)
        now = {n: (root / "inbox" / n).read_bytes() for n in names(root)}
        assert all(now[n] == was for n, was in seen.items())  # each photo only its own
        seen = now
    ids = [f"{OLD}.jpg", f"{OLD}-111111.jpg", f"{OLD}-c-111111.jpg", f"{OLD}-a-1.jpg"]
    assert names(root) == sorted(ids)


def test_the_master_of_another_photo_is_never_overwritten(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    """One went out as a JPEG, the other as a TIFF: only their masters want the same name."""
    a, b = (add_photo(app_client, data_dir) for _ in range(2))
    tid = folder_target(app_client)
    run(app_client, data_dir, [a], tid, include_master=True)
    run(app_client, data_dir, [a], tid, include_master=True, format="tiff")
    mine = [f"{OLD}-master.tif", f"{OLD}.jpg", f"{OLD}.tif"]
    assert names(root) == mine  # its own master may be written again
    run(app_client, data_dir, [b], tid, include_master=True, format="tiff")
    own = f"{OLD}-{b[-6:]}"
    assert names(root) == sorted([*mine, f"{own}.tif", f"{own}-master.tif"])


@pytest.mark.parametrize("answer", [None, errno.EINVAL, errno.EACCES, errno.EBADF, errno.EIO])
def test_a_folder_is_synced_after_the_new_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: int | None
) -> None:
    """Not every mounted share can do it; a disk that fails is another matter."""
    src, real, synced = tmp_path / "a", os.fsync, []
    src.write_bytes(b"x")
    target = FolderTransport(tmp_path, "inbox")

    def fsync(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            synced.append(os.listdir(fd))
            if answer:
                raise OSError(answer, "")
        real(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    if answer == errno.EIO:
        with pytest.raises(TransportError, match="upload_failed"):
            target.put(src, "b.jpg")
    else:
        assert target.put(src, "b.jpg") == "b.jpg"
    assert synced == [["b.jpg"]]


def test_a_folder_that_cannot_be_opened_still_takes_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, real = tmp_path / "a", os.open
    src.write_bytes(b"x")
    target = FolderTransport(tmp_path, "inbox")

    def refuse(path: Any, flags: int, *args: Any, **kw: Any) -> int:
        if Path(path) == target.dir:
            raise PermissionError(errno.EACCES, "")
        return real(path, flags, *args, **kw)

    monkeypatch.setattr(os, "open", refuse)
    assert target.put(src, "b.jpg") == "b.jpg"
    assert (target.dir / "b.jpg").read_bytes() == b"x"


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


def payload(client: TestClient, job: str) -> dict[str, Any]:
    with Session(client.app.state.engine) as s:  # type: ignore[attr-defined]
        return dict(s.get_one(Job, job).payload)


def dies(monkeypatch: pytest.MonkeyPatch, after: str | None = None, before: str = "?") -> None:
    """The folder target fails: with the file whose name ends with `after` in place already (no
    answer came back), with the one that ends with `before` not even begun."""
    real = FolderTransport.put

    def put(self: FolderTransport, src: Path, name: str, **kw: Any) -> str:
        if name.endswith(before):
            raise TransportError("upload_failed")
        ref = real(self, src, name, **kw)
        if after and name.endswith(after):
            raise TransportError("upload_failed")
        return ref

    monkeypatch.setattr(FolderTransport, "put", put)


def names(root: Path) -> list[str]:
    return sorted(p.name for p in (root / "inbox").iterdir())


OLD = "1975-06-01_Izmir_Konak_001"


@pytest.mark.parametrize("last", [".jpg", "-master.tif"])
def test_a_retry_leaves_nothing_under_a_name_with_the_old_place(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch, last: str
) -> None:
    pid = add_photo(app_client, data_dir)
    with monkeypatch.context() as m:
        dies(m, after=last)
        job = run(app_client, data_dir, [pid], folder_target(app_client), include_master=True)
    assert f"{OLD}{last}" in names(root)
    assert app_client.patch(f"/api/photos/{pid}", json={"place": None}).status_code == 200
    run_export(payload(app_client, job))
    new = "1975-06-01_unknown_001"
    assert names(root) == [f"{new}-master.tif", f"{new}.jpg"]


def test_a_retry_with_the_same_name_makes_no_second_file(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = add_photo(app_client, data_dir)
    with monkeypatch.context() as m:
        dies(m, after=".jpg")
        job = run(app_client, data_dir, [pid], folder_target(app_client))
    run_export(payload(app_client, job))
    assert names(root) == [f"{OLD}.jpg"]


@pytest.mark.parametrize("changed", [False, True])
def test_a_retry_leaves_the_file_of_another_photo_alone(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch,
    changed: bool,
) -> None:  # fmt: skip
    """The name of a failed photo was free, so the next photo of that day and place took it."""
    first = add_photo(app_client, data_dir)
    second = add_photo(app_client, data_dir, description="another one")
    target = folder_target(app_client)
    with monkeypatch.context() as m:
        dies(m, before=".jpg")
        job = run(app_client, data_dir, [first], target)
    run(app_client, data_dir, [second], target)
    [theirs] = (root / "inbox").iterdir()
    assert theirs.name == f"{OLD}.jpg"
    before = theirs.read_bytes()
    if changed:
        app_client.patch(f"/api/photos/{first}", json={"place": None})
    run_export(payload(app_client, job))
    assert theirs.read_bytes() == before and len(names(root)) == 2


def test_an_old_file_that_cannot_be_removed_is_not_forgotten(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = add_photo(app_client, data_dir)
    with monkeypatch.context() as m:
        dies(m, after=".jpg")
        job = run(app_client, data_dir, [pid], folder_target(app_client))
    app_client.patch(f"/api/photos/{pid}", json={"place": None})

    def refuse(self: FolderTransport, name: str) -> None:
        raise TransportError("upload_failed")

    with monkeypatch.context() as m:
        m.setattr(FolderTransport, "remove", refuse)
        with pytest.raises(jobs.JobError):
            run_export(payload(app_client, job))
    assert names(root) == [f"{OLD}.jpg"]
    run_export(payload(app_client, job))
    assert names(root) == ["1975-06-01_unknown_001.jpg"]


def fails_then_sent_again(
    client: TestClient, data: Path, m: pytest.MonkeyPatch, pid: str, second: str, **opt: Any
) -> str:
    """The first job of `pid` failed before its file landed, then a second one was done under the
    free name, with the same bytes. Returns the first."""
    first = folder_target(client)
    with m.context() as c:
        dies(c, before=".jpg")
        job = run(client, data, [pid], first)
    run(client, data, [pid], first if second == "same" else folder_target(client, second), **opt)
    return job


@pytest.mark.parametrize("second", ["same", "inbox", "x/../inbox"])
def test_a_retry_never_takes_the_file_of_a_done_export_away(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    pid = add_photo(app_client, data_dir)
    job = fails_then_sent_again(app_client, data_dir, monkeypatch, pid, second)
    before = (root / "inbox" / f"{OLD}.jpg").read_bytes()
    with monkeypatch.context() as m:
        dies(m, before=".jpg")
        with pytest.raises(jobs.JobError):
            run_export(payload(app_client, job))
    assert names(root) == [f"{OLD}.jpg"]
    assert (root / "inbox" / f"{OLD}.jpg").read_bytes() == before
    run_export(payload(app_client, job))
    assert names(root) == [f"{OLD}.jpg"]


@pytest.mark.parametrize("status", ["done", "running", "queued"])
def test_the_file_of_another_export_stays_and_the_retry_takes_the_new_name(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    pid = add_photo(app_client, data_dir)
    job = fails_then_sent_again(app_client, data_dir, monkeypatch, pid, "same")
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.query(Export).filter_by(status="done").one().status = status
    app_client.patch(f"/api/photos/{pid}", json={"place": None})
    run_export(payload(app_client, job))
    assert names(root) == [f"{OLD}.jpg", "1975-06-01_unknown_001.jpg"]


def blocked(client: TestClient, job: str) -> None:
    """The job runs, and its photo waits for the user to look after the old file."""
    with pytest.raises(jobs.JobError):
        run_export(payload(client, job))
    assert [e["error"] for e in summary(client, job)["errors"]] == ["old_file_left"]


@pytest.mark.parametrize("end", ["clear", "delete"])
def test_a_retry_says_so_when_the_old_file_may_be_another_exports(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    pid = add_photo(app_client, data_dir)
    job = fails_then_sent_again(app_client, data_dir, monkeypatch, pid, "same")
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        share = ExportTarget(kind="smb", name="n", config=SHARE)  # it may be the same folder
        s.add(share)
        s.flush()
        s.query(Export).filter_by(status="done").one().target_id = share.id
    app_client.patch(f"/api/photos/{pid}", json={"place": None})
    for _ in range(2):
        blocked(app_client, job)
        assert names(root) == [f"{OLD}.jpg"]
    (root / "inbox" / f"{OLD}.jpg").rename(root / "kept.jpg")  # as the message advises
    run_export(payload(app_client, job))
    assert names(root) == ["1975-06-01_unknown_001.jpg"]
    assert summary(app_client, job)["done"] == 1
    if end == "clear":
        cleanup.run_cleanup({"mode": "exported"})
    else:
        r = app_client.post("/api/photos/delete", json={"ids": [pid]})
        assert r.status_code < 300, r.text
    assert app_client.get(f"/api/photos/{pid}").status_code == 404


@pytest.mark.parametrize("edit", [{"config": {"path": "x/../inbox"}}, {"name": "new"}])
def test_an_export_is_no_sure_owner_once_its_target_was_edited(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch,
    edit: dict[str, Any],
) -> None:  # fmt: skip
    pid = add_photo(app_client, data_dir)
    job = fails_then_sent_again(app_client, data_dir, monkeypatch, pid, "same")
    [target] = app_client.get("/api/targets").json()
    assert app_client.patch(f"/api/targets/{target['id']}", json=edit).status_code == 200
    app_client.patch(f"/api/photos/{pid}", json={"place": None})
    if "config" in edit:
        blocked(app_client, job)
        assert names(root) == [f"{OLD}.jpg"]
    else:
        run_export(payload(app_client, job))
        assert names(root) == [f"{OLD}.jpg", "1975-06-01_unknown_001.jpg"]


def test_nothing_is_removed_at_a_place_the_target_was_moved_to(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = add_photo(app_client, data_dir)
    target = folder_target(app_client, "former")
    with monkeypatch.context() as m:
        dies(m, after=".jpg")
        job = run(app_client, data_dir, [pid], target)
    (root / "inbox").mkdir()
    shutil.copy(root / "former" / f"{OLD}.jpg", root / "inbox")  # not by us
    app_client.patch(f"/api/targets/{target}", json={"config": {"path": "inbox"}})
    app_client.patch(f"/api/photos/{pid}", json={"place": None})
    blocked(app_client, job)
    assert names(root) == [f"{OLD}.jpg"]


def test_an_export_to_another_folder_does_not_hold_the_old_name(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = add_photo(app_client, data_dir)
    with monkeypatch.context() as m:
        dies(m, after=".jpg")
        job = run(app_client, data_dir, [pid], folder_target(app_client))
    run(app_client, data_dir, [pid], folder_target(app_client, "elsewhere"))
    app_client.patch(f"/api/photos/{pid}", json={"place": None})
    run_export(payload(app_client, job))
    assert names(root) == ["1975-06-01_unknown_001.jpg"]


def test_a_retry_leaves_the_master_of_another_export(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second one sent a TIFF, so only the masters of the two have the same name."""
    pid = add_photo(app_client, data_dir)
    target = folder_target(app_client)
    with monkeypatch.context() as m:
        dies(m, after=".jpg")
        job = run(app_client, data_dir, [pid], target, include_master=True)
    run(app_client, data_dir, [pid], target, include_master=True, format="tiff")
    app_client.patch(f"/api/photos/{pid}", json={"place": None})
    run_export(payload(app_client, job))
    new = "1975-06-01_unknown_001"  # only our own JPEG went
    assert names(root) == [f"{OLD}-master.tif", f"{OLD}.tif", f"{new}-master.tif", f"{new}.jpg"]


SHARE = {"host": "nas", "share": "photos", "username": "u", "path": "a/b"}


@pytest.mark.parametrize(
    ("kind", "change", "same"),
    [
        ("smb", {}, True),
        ("smb", {"path": "\\a\\b\\"}, True),
        ("smb", {"path": "A/b"}, None),  # the server may tell them apart
        ("smb", {"path": "a/c"}, False),
        ("smb", {"path": "a/c", "host": "nas.lan"}, None),  # may be the same machine
        ("smb", {"path": "b", "share": "a"}, None),  # one share may lie in another
        ("sftp", {"path": "a/b"}, None),  # another protocol
        ("folder", {"path": "elsewhere"}, None),  # may be a mount of it
        ("immich", {}, False),  # has no names
    ],
)
def test_whether_two_targets_are_one_place(
    kind: str, change: dict[str, Any], same: bool | None
) -> None:
    ours = ExportTarget(id="1", kind="smb", config=SHARE)
    assert exports.one_place(ours, ExportTarget(id="2", kind=kind, config=SHARE | change)) is same


def test_an_absolute_path_may_be_the_one_below_the_logins_folder() -> None:
    one, two = (
        ExportTarget(id=path, kind="sftp", config={"host": "nas", "username": "u", "path": path})
        for path in ("a/b", "/srv/a/b")
    )
    assert exports.one_place(one, two) is None


def test_a_retry_from_before_the_update_overwrites_its_name(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = add_photo(app_client, data_dir)
    with monkeypatch.context() as m:
        dies(m, after=".jpg")
        job = run(app_client, data_dir, [pid], folder_target(app_client))
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.query(Export).one().size = None  # no size was kept
    run_export(payload(app_client, job))
    assert names(root) == [f"{OLD}.jpg"]


@pytest.mark.parametrize("there", [True, False])
def test_a_retry_from_before_the_update_with_a_new_name(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch, there: bool
) -> None:
    pid = add_photo(app_client, data_dir)
    with monkeypatch.context() as m:
        dies(m, **({"after": ".jpg"} if there else {"before": ".jpg"}))
        job = run(app_client, data_dir, [pid], folder_target(app_client))
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.query(Export).one().size = None
    app_client.patch(f"/api/photos/{pid}", json={"place": None})
    if there:
        blocked(app_client, job)
        (root / "inbox" / f"{OLD}.jpg").unlink()
    run_export(payload(app_client, job))
    assert names(root) == ["1975-06-01_unknown_001.jpg"]


@pytest.mark.parametrize("changed", [False, True])
def test_a_retry_from_before_the_update_leaves_another_photos_file(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch,
    changed: bool,
) -> None:  # fmt: skip
    first, second = add_photo(app_client, data_dir), add_photo(app_client, data_dir)
    target = folder_target(app_client)
    with monkeypatch.context() as m:
        dies(m, before=".jpg")
        job = run(app_client, data_dir, [first], target)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.query(Export).one().size = None
    run(app_client, data_dir, [second], target)
    theirs = root / "inbox" / f"{OLD}.jpg"
    before = theirs.stat()
    if changed:
        app_client.patch(f"/api/photos/{first}", json={"place": None})
    run_export(payload(app_client, job))
    assert theirs.stat() == before and len(names(root)) == 2


def test_folders_that_differ_in_case_may_be_one(root: Path) -> None:
    one, two = (ExportTarget(id=p, kind="folder", config={"path": p}) for p in ("Yaz", "yaz"))
    assert exports.one_place(one, two) is None
    (root / "Yaz").mkdir()
    assert exports.one_place(one, two) is None
    (root / "yaz").mkdir()
    assert exports.one_place(one, two) is False
    other = ExportTarget(id="3", kind="folder", config={"path": "x/../yaz"})
    assert exports.one_place(two, other) is True


def test_an_environment_that_moves_a_target_forgets_what_was_seen_there(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    engine, key = app_client.app.state.engine, app_client.app.state.secret_key  # type: ignore[attr-defined]
    env: dict[str, str] = {}
    declare(env, "BOX", "folder", {"path": "inbox"})
    provision(engine, key, env)
    pid = add_photo(app_client, data_dir)
    run(app_client, data_dir, [pid], str(provisioned(app_client)["box"]["id"]))
    for path in ("inbox", "elsewhere"):
        declare(env, "BOX", "folder", {"path": path})
        provision(engine, key, env)
        with Session(engine) as s:
            assert (s.query(Export).one().size is None) == (path == "elsewhere")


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


# --- photos from discs (m36) ---------------------------------------------------------------

needs_exiftool = pytest.mark.skipif(
    shutil.which("exiftool") is None, reason="exiftool not installed here"
)


def add_original(
    client: TestClient, data: Path, suffix: str = ".jpg", n: int = 0, **kw: Any
) -> str:
    """A ready disc photo of Bursa, taken 2004-08-14 15:22:31, with its file."""
    from test_metadata_export import camera_jpeg, picture

    folder = data / "photos" / f"disc-{n}"
    folder.mkdir(parents=True)
    master = folder / f"original-0123456789ab{suffix}"
    if suffix == ".jpg":
        camera_jpeg(master)
    else:
        picture().write_to_file(str(master))
    file = PhotoOriginal(
        path="DCIM/IMG_1.JPG", sha256=f"sha-{n}", size=1, width=120, height=80,
        format={".jpg": "jpeg", ".tif": "tiff", ".png": "png"}[suffix],
        taken_at="2004-08-14T15:22:31", lat=40.18, lon=29.06,
        source_path=f"photos/disc-{n}/source.bmp" if suffix == ".png" else None,
    )  # fmt: skip
    mine: dict[str, Any] = {
        "colour": {"enabled": False}, "date_kind": "exact", "date_from": "2004-08-14",
        "date_to": "2004-08-14", "lat": 40.18, "lon": 29.06, "place_name": "Bursa, Bursa, Türkiye",
        "phash": "aa", "dhash": "bb",
    }  # fmt: skip
    with Session(client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        photo = Photo(
            index=n, rect={}, status="ready", master_path=str(master.relative_to(data)),
            original=file, **(mine | kw),
        )  # fmt: skip
        s.add(photo)
        s.flush()
        preview = data / "photos" / photo.id / "preview.jpg"  # as the import leaves it
        preview.parent.mkdir()
        picture().write_to_file(str(preview))
        return photo.id


def known(client: TestClient) -> dict[str, str]:
    with Session(client.app.state.engine) as s:  # type: ignore[attr-defined]
        return {k.sha256: k.why for k in s.query(KnownFile)}


def add_name(client: TestClient, photo_id: str, name: str) -> None:
    with Session(client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        person = Person(name=name)
        s.add(person)
        s.flush()
        sample = FaceSample(person_id=person.id, crop_path="c.jpg")
        s.add(sample)
        s.flush()
        box = {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}
        s.add(PhotoFace(photo_id=photo_id, box=box, sample_id=sample.id))


@needs_exiftool
def test_an_untouched_disc_photo_is_sent_as_its_file(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    from test_metadata_export import everything, image_data

    pid = add_original(app_client, data_dir)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.add(KnownFile(sha256="sha-0", why="deleted"))  # deleted once, imported again
    # format, quality and the lossless master are for photos that were changed
    options = {"format": "tiff", "jpeg_quality": 10, "include_master": True}
    run(app_client, data_dir, [pid], folder_target(app_client), **options)
    [out] = (root / "inbox").iterdir()
    assert out.name == "2004-08-14_Bursa_Bursa_Türkiye_001.jpg"
    [master] = data_dir.glob("photos/*/original-*")
    assert image_data(out) == image_data(master)
    tags = everything(out)
    assert tags["ExifIFD:DateTimeOriginal"] == "2004:08:14 15:22:31"
    assert tags["XMP-photoshop:City"] == "Bursa" and "GPS:GPSLatitude" in tags
    assert known(app_client) == {"sha-0": "exported"}


@needs_exiftool
def test_untouched_disc_photos_share_one_exiftool(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """To start it for every read and write was nine tenths of an export's time."""
    started = []
    start = exiftool._start
    monkeypatch.setattr(exiftool, "_start", lambda: started.append(1) or start())
    monkeypatch.setattr(exiftool, "_single_run", None)
    ids = [add_original(app_client, data_dir, n=n, phash=f"a{n}") for n in range(3)]
    run(app_client, data_dir, ids, folder_target(app_client))
    assert len(list((root / "inbox").iterdir())) == 3 and len(started) == 1


@needs_exiftool
@pytest.mark.parametrize("faded", [False, True])
def test_a_disc_photo_sent_before_its_analysis_gets_its_colour_now(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch, faded: bool
) -> None:
    """Its album corrects colours, and `photo_analyse` has not come to it yet."""
    from test_metadata_export import image_data

    pid = add_original(app_client, data_dir, colour=None)
    monkeypatch.setattr(restore, "stats_copy", lambda *_: None)
    pick = restore.ColourOut(enabled=faded).model_dump()
    monkeypatch.setattr(restore, "auto_colour", lambda *_: pick)
    [master] = data_dir.glob("photos/*/original-*")
    monkeypatch.setattr(restore, "stats", lambda *_: {})
    monkeypatch.setattr(restore, "global_colour", lambda x, *_: (x * 128).cast("uchar"))
    run(app_client, data_dir, [pid], folder_target(app_client))
    [out] = (root / "inbox").iterdir()
    assert (image_data(out) == image_data(master)) != faded
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        photo = s.get_one(Photo, pid)
        assert photo.colour == pick and photo.status == "exported"


@needs_exiftool
def test_the_users_colour_is_not_overwritten_by_the_exports_pick(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_metadata_export import image_data

    pid = add_original(app_client, data_dir, colour=None)
    mine = restore.ColourOut(enabled=False).model_dump()

    def meanwhile(*_: object) -> None:
        with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
            s.get_one(Photo, pid).colour = mine

    monkeypatch.setattr(restore, "stats_copy", meanwhile)
    monkeypatch.setattr(restore, "auto_colour", lambda *_: restore.ColourOut().model_dump())
    run(app_client, data_dir, [pid], folder_target(app_client))
    [out], [master] = (root / "inbox").iterdir(), data_dir.glob("photos/*/original-*")
    assert image_data(out) == image_data(master)


def test_a_scanned_photo_without_a_colour_goes_out_as_before(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    pid = add_photo(app_client, data_dir)
    run(app_client, data_dir, [pid], folder_target(app_client))
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        photo = s.get_one(Photo, pid)
        assert photo.status == "exported" and photo.colour is None


@needs_exiftool
def test_a_failed_target_leaves_the_file_unknown(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object, **__: object) -> str:
        raise TransportError("upload_failed")

    pid = add_original(app_client, data_dir)
    with monkeypatch.context() as m:
        m.setattr(FolderTransport, "put", refuse)
        job = run(app_client, data_dir, [pid], folder_target(app_client))
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        e = s.query(Export).one()
        assert s.get_one(Photo, pid).status == "ready" and e.status == "failed"
        payload = s.get_one(Job, job).payload
        # the failed attempt sent another kind of file (the photo was changed since)
        e.remote_ref = str(Path(e.remote_ref or "").with_suffix(".png"))
    assert known(app_client) == {}
    run_export(payload)
    assert [p.suffix for p in (root / "inbox").iterdir()] == [".jpg"]
    assert known(app_client) == {"sha-0": "exported"}


@needs_exiftool
def test_a_corrected_disc_photo_is_a_new_jpeg_with_the_cameras_tags(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    from test_metadata_export import everything, image_data, picture

    pid = add_original(app_client, data_dir, colour={"enabled": True}, render_path="photos/r.jpg")
    render = data_dir / "photos" / "r.jpg"
    picture().jpegsave(str(render), Q=restore.RENDER_Q)  # as `restore.make_look` does
    (data_dir / "photos" / pid).mkdir(exist_ok=True)
    shutil.copy(render, data_dir / "photos" / pid / "preview.jpg")
    add_name(app_client, pid, "Ayşe")
    tid = folder_target(app_client)
    run(app_client, data_dir, [pid], tid, include_master=True)
    name = "2004-08-14_Bursa_Bursa_Türkiye_001"
    new, old = root / "inbox" / f"{name}.jpg", root / "inbox" / f"{name}-master.jpg"
    assert {p.name for p in (root / "inbox").iterdir()} == {old.name, new.name}
    assert image_data(new) == image_data(render)
    assert image_data(old) == image_data(next(data_dir.glob("photos/*/original-*")))
    for tags in (everything(new), everything(old)):
        assert (tags["IFD0:Make"], tags["IFD0:Model"]) == ("Canon", "Canon PowerShot A70")
        assert tags["ExifIFD:DateTimeOriginal"] == "2004:08:14 15:22:31"
        assert tags["XMP-iptcExt:PersonInImage"] == "Ayşe"
    new.unlink()
    old.unlink()
    run(app_client, data_dir, [pid], tid, include_master=True, strip_faces=True)
    files = list((root / "inbox").iterdir())
    assert len(files) == 2 and not any("Ayşe".encode() in p.read_bytes() for p in files)
    for n, options in enumerate(({"format": "tiff"}, {"jpeg_quality": 80})):
        run(app_client, data_dir, [pid], tid, **options)
        assert len(list((root / "inbox").iterdir())) == 3 + n


@needs_exiftool
def test_a_bmp_from_a_disc_is_sent_as_png(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    from test_metadata_export import everything, picture

    pid = add_original(app_client, data_dir, ".png")
    bmp = data_dir / "photos" / "disc-0" / "source.bmp"
    bmp.write_bytes(b"BM")
    add_name(app_client, pid, "Ayşe")
    run(app_client, data_dir, [pid], folder_target(app_client))
    [out] = (root / "inbox").iterdir()
    tags = everything(out)
    assert out.suffix == ".png" and bmp.exists()  # the BMP is there until cleanup
    assert (pyvips.Image.new_from_file(str(out)).numpy() == picture().numpy()).all()
    assert tags["ExifIFD:DateTimeOriginal"] == "2004:08:14 15:22:31"
    assert tags["XMP-photoshop:City"] == "Bursa" and "GPS:GPSLatitude" in tags
    assert tags["XMP-iptcExt:PersonInImage"] == "Ayşe"


@needs_exiftool
@pytest.mark.parametrize(
    ("suffix", "mime"), [(".jpg", b"image/jpeg"), (".png", b"image/png"), (".tif", b"image/tiff")]
)
def test_immich_gets_the_right_type_and_the_time_of_the_file(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch,
    suffix: str, mime: bytes,
) -> None:  # fmt: skip
    fake, real = FakeImmich(), httpx.Client
    monkeypatch.setattr(
        transports.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(fake.handler))
    )
    body = {"kind": "immich", "name": "i", "config": {"url": "http://immich.test"}}
    tid = app_client.post("/api/targets", json=body | {"secret": "key-1"}).json()["id"]
    pid = add_original(app_client, data_dir, suffix)
    changed = add_original(app_client, data_dir, suffix, n=1, date_from="1999-05-01")
    run(app_client, data_dir, [pid, changed], tid, format="tiff")
    first, second = (u.content for u in fake.uploads)
    assert b"Content-Type: " + mime in first and suffix.encode() + b'"' in first
    assert first.count(b"2004-08-14T15:22:31+00:00") == 2
    assert b'name="deviceAssetId"\r\n\r\n' + pid.encode() + b"\r\n" in first
    assert b'name="deviceId"\r\n\r\nimmascan' in first
    assert second.count(b"1999-05-01T00:00:00+00:00") == 2


@needs_exiftool
def test_sftp_gets_the_file_under_its_own_suffix(
    app_client: TestClient, data_dir: Path, sftp: tuple[SftpServer, Path]
) -> None:
    srv, srv_root = sftp
    body = {"kind": "sftp", "name": "s", "config": sftp_cfg(srv), "secret": PASSWORD}
    tid = app_client.post("/api/targets", json=body).json()["id"]
    ids = [add_original(app_client, data_dir, x, n=i) for i, x in enumerate((".jpg", ".png"))]
    run(app_client, data_dir, ids, tid, format="tiff")
    names = sorted(p.name.rsplit("_", 1)[1] for p in (srv_root / "in/box").iterdir())
    assert names == ["001.jpg", "002.png"]


class Puts:
    """What a folder target was given: the photo ids in order. Those in `refused` fail."""

    def __init__(self) -> None:
        self.given: list[str] = []
        self.refused: set[str] = set()


@pytest.fixture
def puts(monkeypatch: pytest.MonkeyPatch) -> Puts:
    """Slices of one photo each; the files are sent untagged, to be quick."""
    seen, real = Puts(), FolderTransport.put

    def put(self: FolderTransport, src: Path, name: str, **kw: Any) -> str:
        seen.given.append(kw["ident"])
        if kw["ident"] in seen.refused:
            raise TransportError("upload_failed")
        return real(self, src, name, **kw)

    def copy(data: Path, photo: Photo, _quality: object, _q: int, tmp: Path, *_: object) -> Path:
        return Path(shutil.copy(data / str(photo.render_path), tmp / "export.jpg"))

    monkeypatch.setattr(FolderTransport, "put", put)
    monkeypatch.setattr(exports, "export_file", copy)
    monkeypatch.setattr(exports, "SLICE_SECONDS", 0.0)
    return seen


def send(client: TestClient, ids: list[str]) -> str:
    body = {"photo_ids": ids, "target_id": folder_target(client)}
    return str(client.post("/api/exports", json=body).json()["job_id"])


def slices(client: TestClient, job_id: str) -> int:
    """Run the job as the dispatcher does, slice after slice; returns how many."""
    engine = client.app.state.engine  # type: ignore[attr-defined]
    for n in range(1, 200):
        with Session(engine) as s, s.begin():
            job = s.get_one(Job, job_id)
            job.status, job.owner = JobStatus.RUNNING, "test"
            payload = {**job.payload, "_job": [job_id, "test"]}
        error = None
        try:
            run_export(payload)
        except jobs.Again:
            continue
        except jobs.JobError as e:
            error = str(e)
        jobs._finish(engine, job_id, "test", error)
        return n
    raise AssertionError("the job never ends")


def summary(client: TestClient, job_id: str) -> dict[str, Any]:
    r = client.get("/api/exports/summary", params={"job_id": job_id})
    assert r.status_code == 200, r.text
    return dict(r.json())


def test_120_exports_go_in_slices_each_once_and_a_failure_goes_again_alone(
    app_client: TestClient, root: Path, data_dir: Path, puts: Puts
) -> None:
    ids = [add_photo(app_client, data_dir) for _ in range(120)]
    puts.refused.add(ids[40])
    job = send(app_client, ids)
    waiting = {"queued": 120, "running": 0, "done": 0, "failed": 0, "held": 0, "errors": []}
    assert summary(app_client, job) == waiting
    assert slices(app_client, job) == 120
    assert sorted(puts.given) == sorted(ids)  # the failed one was not tried in every slice
    got = summary(app_client, job)
    assert (got["done"], got["failed"], got["queued"]) == (119, 1, 0)
    assert [e["photo_id"] for e in got["errors"]] == [ids[40]]
    state = app_client.get(f"/api/jobs/{job}").json()
    assert (state["status"], state["error"]) == ("failed", "export_failed")

    puts.given.clear()
    puts.refused.clear()
    assert app_client.post(f"/api/jobs/{job}/retry").status_code == 202
    assert summary(app_client, job)["queued"] == 1
    slices(app_client, job)
    assert puts.given == [ids[40]] and summary(app_client, job)["done"] == 120
    assert app_client.get(f"/api/jobs/{job}").json()["status"] == "done"
    assert len(list((root / "inbox").iterdir())) == 120


def test_a_retry_queued_before_the_update_still_sends_its_failed_photos(
    app_client: TestClient, root: Path, data_dir: Path, puts: Puts
) -> None:
    ids = [add_photo(app_client, data_dir) for _ in range(3)]
    job = send(app_client, ids)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        for e in s.query(Export):  # the retry of an older version only queued the job
            e.status, e.attempts = "failed", 1
    puts.refused.add(ids[1])
    slices(app_client, job)
    assert sorted(puts.given) == sorted(ids)  # what fails again does not go round for ever
    got = summary(app_client, job)
    assert (got["done"], got["failed"]) == (2, 1)


def test_a_photo_that_killed_the_worker_goes_last(
    app_client: TestClient, root: Path, data_dir: Path, puts: Puts
) -> None:
    ids = [add_photo(app_client, data_dir) for _ in range(3)]
    job = send(app_client, ids)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.query(Export).filter_by(photo_id=ids[0]).one().status = "running"
    slices(app_client, job)
    assert puts.given == [ids[1], ids[2], ids[0]]


def test_photos_cleaned_up_between_slices_count_as_done(
    app_client: TestClient, root: Path, data_dir: Path, puts: Puts
) -> None:
    app_client.patch("/api/cleanup", json={"policy": "auto"})
    ids = []
    for n in range(2):  # each with its own file: the cleanup deletes it
        ids.append(add_photo(app_client, data_dir))
        with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
            shutil.copy(data_dir / "r" / "p.jpg", data_dir / "r" / f"{n}.jpg")
            s.get_one(Photo, ids[n]).render_path = f"r/{n}.jpg"
    job = send(app_client, ids)
    slices(app_client, job)
    done = {"queued": 0, "running": 0, "done": 2, "failed": 0, "held": 0, "errors": []}
    assert summary(app_client, job) == done
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert s.query(Photo).count() == 0
    assert app_client.get("/api/exports/summary", params={"job_id": "x"}).status_code == 404


@needs_exiftool
def test_candidates_by_album_say_which_are_disc_photos(
    app_client: TestClient, data_dir: Path
) -> None:
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        album = Album(name="Disc 1")
        s.add(album)
        s.flush()
        album_id = album.id
    scan = add_photo(app_client, data_dir)
    disc = add_original(app_client, data_dir, album_id=album_id)

    def ask(**params: str) -> list[tuple[str, bool]]:
        got = app_client.get("/api/exports/candidates", params=params).json()
        return [(c["id"], c["digital"]) for c in got]

    assert ask() == [(scan, False), (disc, True)]
    assert ask(album="default") == [(scan, False)] and ask(album=album_id) == [(disc, True)]


@pytest.mark.parametrize(("n", "code"), [(10_000, 409), (10_001, 422)])  # 409: not ready
def test_ten_thousand_photos_fit_into_one_send(
    app_client: TestClient, root: Path, n: int, code: int
) -> None:
    body = {"photo_ids": ["x"] * n, "target_id": folder_target(app_client)}
    assert app_client.post("/api/exports", json=body).status_code == code


# --- what the user removed is not kept, whatever the hint says ------------------------------

FILES = {"date": {"date": {"kind": "exact", "from": "2004-08-14", "to": "2004-08-14"}},
         "place": {"place": {"name": "Bursa", "lat": 40.18, "lon": 29.06}}}  # fmt: skip
OWN = {"date": {"date": {"kind": "year", "from": "1999-01-01", "to": "1999-12-31"}},
       "place": {"place": {"name": "Ankara", "lat": 39.93, "lon": 32.86}}}  # fmt: skip
CLEAR = {"date": {"date": {"kind": "none"}}, "place": {"place": None}}
ALBUM = {f: {f"{f}_from_album": True} for f in CLEAR}
UNSET: dict[str, dict[str, Any]] = {
    "date": {"date_kind": "none", "date_from": None, "date_to": None},
    "place": {"lat": None, "lon": None, "place_name": None},
}


def kept(client: TestClient, photo_id: str) -> dict[str, bool]:
    with Session(client.app.state.engine) as s:  # type: ignore[attr-defined]
        photo = s.get_one(Photo, photo_id)
        return {"date": metadata.keeps_date(photo), "place": metadata.keeps_place(photo)}


def hint(client: TestClient, photo_id: str, is_open: bool) -> None:
    with Session(client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        original = s.get_one(Photo, photo_id).original
        assert original
        original.hint_open = is_open


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("is_open", [True, False])
@pytest.mark.parametrize("field", ["date", "place"])
@pytest.mark.parametrize(
    ("there", "steps", "stays"),
    [
        (True, [], True),
        (True, [CLEAR], False),
        (True, [OWN], False),
        (True, [OWN, CLEAR], False),
        (True, [ALBUM], False),
        (True, [CLEAR, FILES], True),
        (True, [OWN, FILES], True),
        (False, [], None),  # as long as it is offered
        (False, [CLEAR], False),
        (False, [OWN], False),
        (False, [OWN, CLEAR], False),
        (False, [ALBUM], False),
        (False, [FILES], True),
    ],
)
def test_a_removed_value_of_the_file_is_never_kept(
    app_client: TestClient, data_dir: Path, there: bool, steps: list[dict[str, Any]],
    stays: bool | None, field: str, is_open: bool, batch: bool,
) -> None:  # fmt: skip
    other = "place" if field == "date" else "date"
    pid = add_original(app_client, data_dir, **UNSET[other], **({} if there else UNSET[field]))
    hint(app_client, pid, is_open)
    for step in steps:
        url, ids = ("/api/photos", {"ids": [pid]}) if batch else (f"/api/photos/{pid}", {})
        assert app_client.patch(url, json=ids | step[field]).status_code == 200
    # the other one is neither accepted nor dropped by that
    assert kept(app_client, pid) == {field: is_open if stays is None else stays, other: is_open}


def undo(client: TestClient, before: dict[str, Any], field: str) -> None:
    """As `undo-meta.ts` does it: what the API said before the edit goes back."""
    if before[f"{field}_from_album"]:
        patch: dict[str, Any] = {field: None, f"{field}_from_album": True}
    else:
        patch = {field: before[field]}
    patch[f"{field}_settled"] = before[f"{field}_settled"]
    r = client.patch(f"/api/photos/{before['id']}", json=patch)
    assert r.status_code == 200, r.text
    assert {k: v for k, v in r.json().items() if k != "updated_at"} == {
        k: v for k, v in before.items() if k != "updated_at"
    }


@needs_exiftool
@pytest.mark.parametrize("field", ["date", "place"])
@pytest.mark.parametrize("state", ["offered", "album", "applied"])
@pytest.mark.parametrize("edits", [[OWN], [CLEAR], [OWN, CLEAR]])
def test_an_edit_and_its_undo_export_what_an_untouched_photo_does(
    app_client: TestClient, root: Path, data_dir: Path,
    field: str, state: str, edits: list[dict[str, Any]],
) -> None:  # fmt: skip
    values = {} if state == "applied" else {**UNSET["date"], **UNSET["place"]}
    pid = add_original(app_client, data_dir, **values)
    hint(app_client, pid, True)
    if state == "album":
        preset = {"name": "Yaz", **OWN["date"], **OWN["place"]}
        album = app_client.post("/api/albums", json=preset).json()["id"]
        r = app_client.post(f"/api/albums/{album}/photos", json={"ids": [pid]})
        assert r.status_code < 300, r.text
    run(app_client, data_dir, [pid], folder_target(app_client, "untouched"))
    said = []
    for edit in edits:
        said.append(app_client.get(f"/api/photos/{pid}").json())
        app_client.patch(f"/api/photos/{pid}", json=edit[field])
    assert kept(app_client, pid)[field] is False
    for before in reversed(said):
        undo(app_client, before, field)
    assert kept(app_client, pid) == {"date": True, "place": True}
    run(app_client, data_dir, [pid], folder_target(app_client, "undone"))
    [a], [b] = (root / "untouched").iterdir(), (root / "undone").iterdir()
    assert a.name == b.name and a.read_bytes() == b.read_bytes()
    body = app_client.patch(f"/api/photos/{pid}", json={"original": "apply"}).json()
    assert body["place"]["lat"] == 40.18 and body["date"]["from"] == "2004-08-14"


def test_the_undo_of_an_answer_after_a_removal_keeps_the_removal(
    app_client: TestClient, data_dir: Path
) -> None:
    pid = add_original(app_client, data_dir, **UNSET["date"])
    hint(app_client, pid, True)
    before = app_client.patch(f"/api/photos/{pid}", json=CLEAR["place"]).json()
    app_client.patch(f"/api/photos/{pid}", json=OWN["place"])
    undo(app_client, before, "place")
    assert kept(app_client, pid) == {"date": True, "place": False}


@needs_exiftool
@pytest.mark.parametrize("answer", ["apply", "dismiss"])
@pytest.mark.parametrize("place_removed", [False, True])
def test_the_undo_of_apply_or_dismiss_opens_the_hint_again(
    app_client: TestClient, root: Path, data_dir: Path, answer: str, place_removed: bool
) -> None:
    pid = add_original(app_client, data_dir, **UNSET["date"], **UNSET["place"])
    hint(app_client, pid, True)
    if place_removed:
        app_client.patch(f"/api/photos/{pid}", json=CLEAR["place"])
    run(app_client, data_dir, [pid], folder_target(app_client, "before"))
    before = app_client.get(f"/api/photos/{pid}").json()
    app_client.patch(f"/api/photos/{pid}", json={"original": answer})
    keys = ("date", "place", "date_settled", "place_settled", "hint_open")
    r = app_client.patch(f"/api/photos/{pid}", json={k: before[k] for k in keys})
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["original"]["hint"] and after["hint_open"]
    assert before | {"updated_at": 0} == after | {"updated_at": 0}
    run(app_client, data_dir, [pid], folder_target(app_client, "undone"))
    [a], [b] = (root / "before").iterdir(), (root / "undone").iterdir()
    assert a.read_bytes() == b.read_bytes()


def test_the_flags_go_only_with_their_fields(app_client: TestClient, data_dir: Path) -> None:
    pid = add_original(app_client, data_dir)
    for body in (
        {"place_settled": False},
        {"date_settled": False, "place": None},
        {"hint_open": True},
        {"hint_open": True, "place": None},
        {"hint_open": True, "original": "dismiss"},
    ):
        assert app_client.patch(f"/api/photos/{pid}", json=body).status_code == 422


@needs_exiftool
def test_a_removed_place_is_not_exported_while_the_date_is_in_doubt(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    from test_metadata_export import everything

    pid = add_original(app_client, data_dir, **UNSET["date"])  # Accept all took the place only
    hint(app_client, pid, True)
    app_client.patch(f"/api/photos/{pid}", json={"place": None})
    run(app_client, data_dir, [pid], folder_target(app_client))
    tags = everything(next((root / "inbox").iterdir()))
    assert not any("GPS" in k or "City" in k for k in tags)
    assert tags["ExifIFD:DateTimeOriginal"] == "2004:08:14 15:22:31"


def test_the_date_is_taken_without_the_place_the_user_removed(
    app_client: TestClient, data_dir: Path
) -> None:
    pid = add_original(app_client, data_dir, **UNSET["date"])
    hint(app_client, pid, True)
    app_client.patch(f"/api/photos/{pid}", json={"place": None})
    body = app_client.patch(f"/api/photos/{pid}", json={"original": "apply"}).json()
    assert body["place"] is None and body["date"]["from"] == "2004-08-14"
    assert kept(app_client, pid) == {"date": True, "place": False}


def test_a_dismissed_value_stays_away_when_the_hint_opens_again(
    app_client: TestClient, data_dir: Path
) -> None:
    """A better copy of the file brought tags that were in a hole."""
    pid = add_original(app_client, data_dir, **UNSET["date"], **UNSET["place"])
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        original = s.get_one(Photo, pid).original
        assert original
        original.lat = original.lon = None
        original.hint_open = True
    app_client.patch(f"/api/photos/{pid}", json={"original": "dismiss"})
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        original = s.get_one(Photo, pid).original
        assert original
        original.lat, original.lon = 40.18, 29.06
    hint(app_client, pid, True)
    assert kept(app_client, pid) == {"date": False, "place": True}  # the place was never answered


# --- the format of a photo (m41) -----------------------------------------------------------


def formats(client: TestClient) -> dict[str, str | None]:
    with Session(client.app.state.engine) as s:  # type: ignore[attr-defined]
        return {e.photo_id: e.format for e in s.query(Export)}


def prefer(client: TestClient, photo_id: str, scan: str | None, album: str | None) -> str:
    """The photo's scan and a new album of its own ask for these formats."""
    presets = {"export_format": album}
    aid = client.post("/api/albums", json={"name": "A", "presets": presets}).json()["id"]
    with Session(client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        photo = s.get_one(Photo, photo_id)
        photo.album_id = aid
        s.get_one(Scan, photo.scan_id).export_format = scan
    return str(aid)


def test_the_format_is_the_scans_then_the_albums_then_jpeg(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    ids = [add_photo(app_client, data_dir) for _ in range(5)]
    by_scan, by_album, unset, moved, no_album = ids
    prefer(app_client, by_scan, "jpeg", "tiff")
    pngs = prefer(app_client, by_album, None, "png")
    prefer(app_client, unset, None, None)
    prefer(app_client, moved, None, "tiff")
    assert app_client.post(f"/api/albums/{pngs}/photos", json={"ids": [moved]}).is_success
    disc = add_original(app_client, data_dir)
    tid = folder_target(app_client)
    run(app_client, data_dir, [*ids, disc], tid)
    assert formats(app_client) == {
        by_scan: "jpeg", by_album: "png", unset: "jpeg", moved: "png", no_album: "jpeg",
        disc: "jpeg",
    }  # fmt: skip
    assert len(list((root / "inbox").glob("*.png"))) == 2
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.query(Export).delete()
    run(app_client, data_dir, ids, tid, format="tiff")  # one format for this send
    assert set(formats(app_client).values()) == {"tiff"}
    bad = {"photo_ids": ids, "target_id": tid, "options": {"format": "gif"}}
    assert app_client.post("/api/exports", json=bad).status_code == 422


def test_a_video_has_no_format(app_client: TestClient, root: Path) -> None:
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        video = Photo(index=0, rect={}, master_path="", status="ready", media="video")
        s.add(video)
        s.flush()
        pid = video.id
    body = {"photo_ids": [pid], "target_id": folder_target(app_client)}
    for options in ({}, {"format": "png"}):
        assert app_client.post("/api/exports", json=body | {"options": options}).is_success
        assert formats(app_client) == {pid: None}


def test_a_retry_sends_the_format_of_the_first_try(
    app_client: TestClient, root: Path, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = add_photo(app_client, data_dir)
    aid = prefer(app_client, pid, None, "png")
    with monkeypatch.context() as m:
        dies(m, after="-master.tif")
        job = run(app_client, data_dir, [pid], folder_target(app_client), include_master=True)
    presets = {"presets": {"export_format": "tiff"}}
    assert app_client.patch(f"/api/albums/{aid}", json=presets).is_success
    run_export(payload(app_client, job))
    assert names(root) == [f"{OLD}-master.tif", f"{OLD}.png"]


@pytest.mark.parametrize(("options", "suffix"), [({"format": "tiff"}, ".tif"), ({}, ".jpg")])
def test_a_job_from_before_the_format_was_on_the_row(
    app_client: TestClient, root: Path, data_dir: Path, options: dict[str, str], suffix: str
) -> None:
    pid, tid = add_photo(app_client, data_dir), folder_target(app_client)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        e = Export(photo_id=pid, target_id=tid)
        s.add(e)
        s.flush()
        export_id = e.id
    run_export({"export_ids": [export_id], "options": options})
    assert names(root) == [f"{OLD}{suffix}"]


def test_immich_takes_each_format_as_its_own_asset(
    app_client: TestClient, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, real = FakeImmich(), httpx.Client
    monkeypatch.setattr(
        transports.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(fake.handler))
    )
    body = {"kind": "immich", "name": "i", "config": {"url": "http://immich.test"}}
    tid = app_client.post("/api/targets", json=body | {"secret": "key-1"}).json()["id"]
    pid = add_photo(app_client, data_dir)
    for fmt, ident, mime in (
        ("jpeg", pid, b"image/jpeg"), ("tiff", f"{pid}-tiff", b"image/tiff"),
        ("png", f"{pid}-png", b"image/png"),
    ):  # fmt: skip
        run(app_client, data_dir, [pid], tid, format=fmt)
        sent = fake.uploads[-1].content
        assert b'name="deviceAssetId"\r\n\r\n' + ident.encode() + b"\r\n" in sent
        assert b"Content-Type: " + mime in sent


@needs_exiftool
def test_a_png_has_the_pixels_of_the_tiff_and_all_tags(
    app_client: TestClient, root: Path, data_dir: Path
) -> None:
    from test_metadata_export import everything, picture

    scanned = add_photo(
        app_client, data_dir, date_to="1975-06-01", lat=38.42, lon=-27.13, description="Çay",
        rotation=90,
    )  # fmt: skip
    picture().tiffsave(str(data_dir / "r" / "m.tif"))
    disc = add_original(app_client, data_dir, colour={"enabled": True})
    tid = folder_target(app_client)
    for pid in (scanned, disc):
        add_name(app_client, pid, "Ayşe")
        for fmt in ("tiff", "png"):
            run(app_client, data_dir, [pid], tid, format=fmt)
        [tiff], [png] = (list((root / "inbox").glob(f"*{x}")) for x in (".tif", ".png"))
        a, b = (pyvips.Image.new_from_file(str(p)) for p in (tiff, png))
        assert (a.numpy() == b.numpy()).all() and b.format == "uchar"
        want, got = everything(tiff, "-n"), everything(png, "-n")
        for tag in (
            "ExifIFD:DateTimeOriginal", "GPS:GPSLatitude", "GPS:GPSLatitudeRef",
            "GPS:GPSLongitude", "GPS:GPSLongitudeRef", "XMP-dc:Subject", "IPTC:Keywords",
            "XMP-digiKam:TagsList", "XMP-iptcExt:PersonInImage", "XMP-mwg-rs:RegionInfo",
        ):  # fmt: skip
            assert got[tag] == want[tag], tag
        assert got.get("IFD0:Orientation", 1) == 1
        assert got.get("XMP-dc:Description") == want.get("XMP-dc:Description")
        png.unlink()
        tiff.unlink()
    run(app_client, data_dir, [scanned, disc], tid, format="png", strip_faces=True)
    files = list((root / "inbox").iterdir())
    assert len(files) == 2 and not any("Ayşe".encode() in p.read_bytes() for p in files)


@needs_exiftool
@pytest.mark.parametrize("fmt", ["png", "tiff", "jpeg"])
@pytest.mark.parametrize("suffix", [".png", ".tif", ".jpg"])
def test_text_in_an_original_does_not_come_back_in_a_corrected_export(
    app_client: TestClient, root: Path, data_dir: Path, suffix: str, fmt: str
) -> None:
    from test_metadata_export import everything, tag_file

    pid = add_original(app_client, data_dir, suffix, colour={"enabled": True})
    master = next(data_dir.glob(f"photos/disc-0/original-*{suffix}"))
    texts = {".png": ("PNG:Author", "PNG:Description"), ".tif": ("IFD0:ImageDescription",),
             ".jpg": ("File:Comment", "IFD0:ImageDescription")}[suffix]  # fmt: skip
    tag_file(master, *(f"-{t}=Zeynep" for t in texts))
    assert "Zeynep" in json.dumps(everything(master))
    add_name(app_client, pid, "Zeynep")
    run(app_client, data_dir, [pid], folder_target(app_client), format=fmt, strip_faces=True)
    [out] = (root / "inbox").iterdir()
    # read back: a PNG holds its texts compressed
    assert "Zeynep" not in json.dumps(everything(out)) and b"Zeynep" not in out.read_bytes()
