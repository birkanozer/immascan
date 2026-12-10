"""Where exported files go. Each transport confirms an upload before `put` returns, and raises
`TransportError` with a code (never a message that could carry a credential)."""

import base64
import contextlib
import ftplib
import hashlib
import hmac
import os
import posixpath
import shutil
import socket
import ssl
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import httpx2 as httpx
import paramiko
import smbclient
import smbprotocol.exceptions

TIMEOUT = 20


class TransportError(Exception):
    """`str(e)` is a snake_case code."""


class Transport:
    def exists(self, name: str) -> bool:
        return False

    def put(self, src: Path, name: str, *, created: str | None = None, ident: str = "") -> str:
        """Upload `src` as `name`, verify it arrived, return the reference stored on the export.
        `created` (UTC ISO) and `ident` (the photo id) are for targets that keep metadata."""
        raise NotImplementedError

    def close(self) -> None:
        pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def safe_dir(root: Path, sub: str) -> Path:
    """`sub` below `root`, symlinks and `..` resolved; anything that escapes raises."""
    root = root.resolve()
    d = (root / sub).resolve()  # an absolute `sub` replaces root, the check below rejects it
    if not d.is_relative_to(root):
        raise TransportError("path_outside_root")
    return d


class FolderTransport(Transport):
    # shortcut: a symlink swapped in after this check is not caught, upgrade to openat/O_NOFOLLOW
    # if the export root is ever writable by anyone but the user.
    def __init__(self, root: Path, sub: str) -> None:
        self.dir = safe_dir(root, sub)
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise TransportError("folder_not_writable") from None
        if not os.access(self.dir, os.W_OK):
            raise TransportError("folder_not_writable")

    def exists(self, name: str) -> bool:
        return (self.dir / name).exists()

    def put(self, src: Path, name: str, **_: Any) -> str:
        dest, tmp = self.dir / name, self.dir / f".{name}.part"
        if dest.parent != self.dir:
            raise TransportError("path_outside_root")
        try:
            with src.open("rb") as r, tmp.open("wb") as w:
                while chunk := r.read(1 << 20):
                    w.write(chunk)
                w.flush()
                os.fsync(w.fileno())
            if tmp.stat().st_size != src.stat().st_size:
                raise TransportError("size_mismatch")
            tmp.replace(dest)
        except OSError:
            raise TransportError("upload_failed") from None
        finally:
            tmp.unlink(missing_ok=True)
        return name


def fingerprint(key: paramiko.PKey) -> str:
    """OpenSSH style `SHA256:<base64>`."""
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


class SftpTransport(Transport):
    """Host key: trust on first use. `pinned` is the stored fingerprint; when None the one seen is
    handed to `pin` (which persists it); a different one later is an error, before any login."""

    def __init__(
        self,
        cfg: dict[str, Any],
        password: str | None,
        pin: Callable[[str], None],
    ) -> None:
        self.t: paramiko.Transport | None = None
        try:
            sock = socket.create_connection((cfg["host"], cfg["port"]), TIMEOUT)
            self.t = paramiko.Transport(sock)
            self.t.start_client(timeout=TIMEOUT)
        except OSError, paramiko.SSHException:
            self.close()
            raise TransportError("connect_failed") from None
        try:
            seen = fingerprint(self.t.get_remote_server_key())
            if (pinned := cfg.get("host_key")) is None:
                pin(seen)
            elif not hmac.compare_digest(pinned, seen):
                raise TransportError("host_key_mismatch")
            try:
                self.t.auth_password(cfg["username"], password or "")
            except paramiko.SSHException:
                raise TransportError("auth_failed") from None
            if (sftp := paramiko.SFTPClient.from_transport(self.t)) is None:
                raise TransportError("connect_failed")
            self.sftp = sftp
            self._cd(cfg.get("path", ""))
        except BaseException:
            self.close()
            raise

    def _cd(self, path: str) -> None:
        sftp = self.sftp
        try:
            sftp.chdir(None)
            for i, _ in enumerate(parts := [p for p in path.split("/") if p]):
                sub = ("/" if path.startswith("/") else "") + "/".join(parts[: i + 1])
                try:
                    sftp.stat(sub)
                except OSError:
                    sftp.mkdir(sub)
            if path:
                sftp.chdir(path)
        except OSError:
            raise TransportError("folder_not_writable") from None

    def exists(self, name: str) -> bool:
        try:
            self.sftp.stat(name)
        except OSError:
            return False
        return True

    def put(self, src: Path, name: str, **_: Any) -> str:
        tmp = f".{name}.part"
        try:
            self.sftp.put(str(src), tmp, confirm=True)  # confirm compares the remote size
            if self.exists(name):  # a retry of the same photo; plain rename refuses to overwrite
                self.sftp.remove(name)
            self.sftp.rename(tmp, name)
        except OSError:
            with contextlib.suppress(Exception):
                self.sftp.remove(tmp)
            raise TransportError("upload_failed") from None
        return posixpath.join(self.sftp.getcwd() or "", name)

    def close(self) -> None:
        if self.t is not None:
            self.t.close()


class ReuseTLS(ftplib.FTP_TLS):
    """FTP_TLS whose data connections resume the control connection's TLS session; vsftpd and
    ProFTPD require that by default and stdlib ftplib does not do it."""

    def ntransfercmd(
        self, cmd: str, rest: int | str | None = None
    ) -> tuple[socket.socket, int | None]:
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:  # type: ignore[attr-defined]
            conn = self.context.wrap_socket(
                conn,
                server_hostname=self.host,
                session=self.sock.session,  # type: ignore[union-attr]
            )
        return conn, size


class FtpTransport(Transport):
    def __init__(self, cfg: dict[str, Any], password: str | None) -> None:
        if cfg["tls"]:
            ctx = ssl.create_default_context()
            if not cfg["tls_verify"]:  # self-signed certs are normal on a LAN NAS
                ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            self.ftp: ftplib.FTP = ReuseTLS(context=ctx, timeout=TIMEOUT)
        else:
            self.ftp = ftplib.FTP(timeout=TIMEOUT)
        try:
            self.ftp.connect(cfg["host"], cfg["port"])
            self.ftp.login(cfg["username"], password or "")
            if isinstance(self.ftp, ftplib.FTP_TLS):
                self.ftp.prot_p()
        except ftplib.error_perm:
            self.close()
            raise TransportError("auth_failed") from None
        except OSError, ftplib.Error:
            self.close()
            raise TransportError("connect_failed") from None
        try:
            for part in (p for p in cfg.get("path", "").split("/") if p):
                try:
                    self.ftp.cwd(part)
                except ftplib.error_perm:
                    self.ftp.mkd(part)
                    self.ftp.cwd(part)
            self.ftp.voidcmd("TYPE I")  # SIZE is only reliable in binary mode
        except OSError, ftplib.Error:
            self.close()
            raise TransportError("folder_not_writable") from None

    def _size(self, name: str) -> int | None:
        try:
            return self.ftp.size(name)
        except ftplib.error_perm:
            return None

    def exists(self, name: str) -> bool:
        return self._size(name) is not None

    def put(self, src: Path, name: str, **_: Any) -> str:
        tmp = f".{name}.part"
        try:
            with src.open("rb") as f:
                self.ftp.storbinary(f"STOR {tmp}", f)
            if self._size(name) is not None:  # RNTO onto an existing file is server-dependent
                self.ftp.delete(name)
            self.ftp.rename(tmp, name)
            if self._size(name) != src.stat().st_size:
                with contextlib.suppress(Exception):
                    self.ftp.delete(name)
                raise TransportError("size_mismatch")
        except OSError, ftplib.Error:
            with contextlib.suppress(Exception):
                self.ftp.delete(tmp)
            raise TransportError("upload_failed") from None
        return name

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.ftp.close()


class SmbTransport(Transport):
    def __init__(self, cfg: dict[str, Any], password: str | None) -> None:
        self.host = cfg["host"]
        parts = [cfg["share"], *(p for p in cfg.get("path", "").replace("\\", "/").split("/") if p)]
        self.base = "\\\\" + "\\".join([self.host, *parts])
        try:
            smbclient.register_session(
                self.host,
                username=cfg["username"],
                password=password,
                connection_timeout=TIMEOUT,  # port 445: smbclient's other calls assume it
            )
        except smbprotocol.exceptions.LogonFailure:
            raise TransportError("auth_failed") from None
        except Exception:  # smbprotocol raises its own and OS errors for an unreachable host
            raise TransportError("connect_failed") from None
        try:
            smbclient.makedirs(self.base, exist_ok=True)
        except OSError, smbprotocol.exceptions.SMBException:
            self.close()
            raise TransportError("folder_not_writable") from None

    def _p(self, name: str) -> str:
        return f"{self.base}\\{name}"

    def exists(self, name: str) -> bool:
        return bool(smbclient.path.exists(self._p(name)))

    def put(self, src: Path, name: str, **_: Any) -> str:
        tmp = self._p(f".{name}.part")
        try:
            with src.open("rb") as r, smbclient.open_file(tmp, mode="wb") as w:
                shutil.copyfileobj(r, w, 1 << 20)
            if smbclient.stat(tmp).st_size != src.stat().st_size:
                raise TransportError("size_mismatch")
            smbclient.replace(tmp, self._p(name))
        except OSError, smbprotocol.exceptions.SMBException:
            raise TransportError("upload_failed") from None
        finally:
            with contextlib.suppress(Exception):
                smbclient.remove(tmp)
        return name

    def close(self) -> None:
        with contextlib.suppress(Exception):
            smbclient.delete_session(self.host)


MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".tif": "image/tiff", ".tiff": "image/tiff"}


class ImmichTransport(Transport):
    """`POST /api/assets` with the API key; a duplicate (Immich answers 200) counts as done."""

    def __init__(self, cfg: dict[str, Any], api_key: str | None, http: httpx.Client | None = None):
        self.http = http or httpx.Client(timeout=60, verify=cfg["tls_verify"])
        self.base = cfg["url"].rstrip("/")
        self.headers = {"x-api-key": api_key or "", "Accept": "application/json"}
        try:
            r = self.http.get(f"{self.base}/api/users/me", headers=self.headers)
        except httpx.HTTPError:
            self.close()
            raise TransportError("connect_failed") from None
        # only a 401 is a bad key: a key scoped to uploads gets 403 here and still uploads fine
        if r.status_code == 401:
            self.close()
            raise TransportError("auth_failed")

    def put(self, src: Path, name: str, *, created: str | None = None, ident: str = "") -> str:
        when = created or datetime.now(UTC).isoformat()
        fields = {
            "deviceAssetId": ident or name,
            "deviceId": "immascan",
            "fileCreatedAt": when,
            "fileModifiedAt": when,
            "filename": name,
        }
        try:
            with src.open("rb") as f:
                r = self.http.post(
                    f"{self.base}/api/assets",
                    headers=self.headers,
                    data=fields,
                    files={"assetData": (name, f, MIME.get(src.suffix.lower(), "image/jpeg"))},
                )
            asset = r.json()["id"] if r.status_code in (200, 201) else None
        except httpx.HTTPError, OSError, ValueError, KeyError:
            raise TransportError("upload_failed") from None
        if not isinstance(asset, str):
            raise TransportError("upload_failed")
        return asset

    def close(self) -> None:
        self.http.close()
