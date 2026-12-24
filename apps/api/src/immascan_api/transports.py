"""Where exported files go. Each transport confirms an upload before `put` returns, and raises
`TransportError` with a code (never a message that could carry a credential)."""

import base64
import contextlib
import errno
import ftplib
import hashlib
import hmac
import io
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
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

from immascan_api import outbound
from immascan_api.jobs import JobError

TIMEOUT = 20
CODES = outbound.Codes("invalid_config", "connect_failed", "connect_failed")


class TransportError(Exception):
    """`str(e)` is a snake_case code."""


class Transport:
    def exists(self, name: str) -> bool:
        return False

    def size(self, name: str) -> int | None:
        """Bytes of the file `name`; None when there is none, or the target keeps no names."""
        return None

    def remove(self, name: str) -> None:
        """Delete the file `name`, which is there."""
        raise NotImplementedError

    def put(
        self,
        src: Path,
        name: str,
        *,
        created: str | None = None,
        ident: str = "",
        sidecar: Path | None = None,
    ) -> str:
        """Upload `src` as `name`, verify it arrived, return the reference stored on the export.
        `created` (UTC ISO) and `ident` (the photo id) are for targets that keep metadata.
        `sidecar`: an XMP file for it, there as `<name>.xmp` before `src` is."""
        if sidecar:
            self._put(sidecar, f"{name}.xmp")
        return self._put(src, name)

    def _put(self, src: Path, name: str) -> str:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def vet(host: str) -> list[str]:
    """Resolve `host` once; return every address (all vetted) to try in turn. A target may be on
    the LAN or the internet, so only the always-bad destinations are refused (`invalid_config`):
    loopback, link-local, metadata, CGNAT, NAT64, embedded IPv4. No answer is `connect_failed`."""
    try:
        return list(dict.fromkeys(a.split("%")[0] for a in outbound.vet(host, codes=CODES)))
    except JobError as e:
        raise TransportError(str(e)) from None


def first[T](host: str, connect: Callable[[str], T]) -> T:
    """`connect` to the vetted addresses of `host` in turn (a dual-stack host may answer on only
    one family); the first that works wins, else the last error is raised."""
    err = OSError("no address")
    for addr in vet(host):
        try:
            return connect(addr)
        except OSError as e:
            err = e
    raise err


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
        if not root.is_dir():  # the image has no /export: the compose file did not mount it
            raise TransportError("export_root_missing")
        self.dir = safe_dir(root, sub)
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise TransportError("folder_not_writable") from None
        if not os.access(self.dir, os.W_OK):
            raise TransportError("folder_not_writable")

    def exists(self, name: str) -> bool:
        return (self.dir / name).exists()

    def size(self, name: str) -> int | None:
        try:
            return (self.dir / name).stat().st_size
        except FileNotFoundError:
            return None

    def remove(self, name: str) -> None:
        try:
            (self.dir / name).unlink()
        except OSError:
            raise TransportError("upload_failed") from None

    def _put(self, src: Path, name: str) -> str:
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
            try:
                fd = os.open(self.dir, os.O_RDONLY)
            except OSError:
                return name  # a mount whose folders cannot be opened has no such sync
            try:
                os.fsync(fd)  # the new name too, before the photo counts as sent
            except OSError as e:
                if e.errno in (errno.EIO, errno.ENOSPC, errno.EDQUOT):
                    raise  # any other answer: a mount that has no such thing for folders
            finally:
                os.close(fd)
        except OSError:
            raise TransportError("upload_failed") from None
        finally:
            tmp.unlink(missing_ok=True)
        return name


def fingerprint(key: paramiko.PKey) -> str:
    """OpenSSH style `SHA256:<base64>`."""
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


def load_key(text: str, passphrase: str | None) -> paramiko.PKey:
    """An OpenSSH, PEM or PKCS#8 private key (RSA, ECDSA, Ed25519) from pasted text, in memory
    only; other types (DSA, security keys such as ed25519-sk) are `key_invalid`.
    Raises `key_passphrase_required` (encrypted, none given), `key_not_encrypted` (a passphrase
    for a plain key: it would be stored for nothing and hide a mix-up) or `key_invalid`."""
    text = text.replace("\r\n", "\n").strip() + "\n"
    data, pw = text.encode(), passphrase.encode() if passphrase else None
    loaded: object
    try:
        try:
            loaded = serialization.load_ssh_private_key(data, pw)
        except ValueError:
            loaded = serialization.load_pem_private_key(data, pw)
    except TypeError:  # encrypted without a passphrase, or a passphrase for a plain key
        raise TransportError(
            "key_passphrase_required" if pw is None else "key_not_encrypted"
        ) from None
    except Exception:  # garbage, wrong passphrase, UnsupportedAlgorithm (ed25519-sk, ...)
        raise TransportError("key_invalid") from None
    cls: type[paramiko.PKey]
    if isinstance(loaded, rsa.RSAPrivateKey):
        cls = paramiko.RSAKey
    elif isinstance(loaded, ed25519.Ed25519PrivateKey):
        cls = paramiko.Ed25519Key
    elif isinstance(loaded, ec.EllipticCurvePrivateKey):
        cls = paramiko.ECDSAKey
    else:
        raise TransportError("key_invalid")
    try:  # paramiko reads OpenSSH form only: hand it the decrypted key in that form (PKCS#8)
        plain = loaded.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.NoEncryption(),
        )
        return cls.from_private_key(io.StringIO(plain.decode()))
    except Exception:
        raise TransportError("key_invalid") from None


class SftpTransport(Transport):
    """Host key: trust on first use. `pinned` is the stored fingerprint; when None the one seen is
    handed to `pin` (which persists it); a different one later is an error, before any login.
    With a `key`, `password` is its passphrase and the login is by key."""

    def __init__(
        self,
        cfg: dict[str, Any],
        password: str | None,
        pin: Callable[[str], None],
        key: str | None = None,
    ) -> None:
        self.t: paramiko.Transport | None = None
        pkey = load_key(key, password) if key else None  # before any network
        try:
            sock = first(
                cfg["host"], lambda addr: socket.create_connection((addr, cfg["port"]), TIMEOUT)
            )
            self.t = paramiko.Transport(sock)
            self.t.start_client(timeout=TIMEOUT)
        except OSError, paramiko.SSHException:
            self.close()
            raise TransportError("connect_failed") from None
        except TransportError:  # a refused address
            self.close()
            raise
        try:
            seen = fingerprint(self.t.get_remote_server_key())
            if (pinned := cfg.get("host_key")) is None:
                pin(seen)
            elif not hmac.compare_digest(pinned, seen):
                raise TransportError("host_key_mismatch")
            try:
                if pkey is not None:
                    self.t.auth_publickey(cfg["username"], pkey)
                else:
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

    def size(self, name: str) -> int | None:
        try:
            return self.sftp.stat(name).st_size
        except FileNotFoundError:
            return None

    def remove(self, name: str) -> None:
        try:
            self.sftp.remove(name)
        except OSError:
            raise TransportError("upload_failed") from None

    def _put(self, src: Path, name: str) -> str:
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
            first(cfg["host"], lambda addr: self.ftp.connect(addr, cfg["port"]))
            self.ftp.host = cfg["host"]  # TLS server name and certificate check use the name
            self.ftp.login(cfg["username"], password or "")
            if isinstance(self.ftp, ftplib.FTP_TLS):
                self.ftp.prot_p()
        except ftplib.error_perm:
            self.close()
            raise TransportError("auth_failed") from None
        except OSError, ftplib.Error:
            self.close()
            raise TransportError("connect_failed") from None
        except TransportError:  # a refused address
            self.close()
            raise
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

    def size(self, name: str) -> int | None:
        try:
            return self.ftp.size(name)
        except ftplib.error_perm:
            return None

    def exists(self, name: str) -> bool:
        return self.size(name) is not None

    def remove(self, name: str) -> None:
        try:
            self.ftp.delete(name)
        except OSError, ftplib.Error:
            raise TransportError("upload_failed") from None

    def _put(self, src: Path, name: str) -> str:
        tmp = f".{name}.part"
        try:
            with src.open("rb") as f:
                self.ftp.storbinary(f"STOR {tmp}", f)
            if self.size(name) is not None:  # RNTO onto an existing file is server-dependent
                self.ftp.delete(name)
            self.ftp.rename(tmp, name)
            if self.size(name) != src.stat().st_size:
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
        # shortcut: smbclient resolves the name itself (an IP breaks Kerberos and IPv6 UNC paths),
        # so DNS could change between this check and the connect; upgrade to connecting by the
        # checked address if SMB targets ever need to be safe against a hostile resolver.
        vet(self.host)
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

    def size(self, name: str) -> int | None:
        return smbclient.stat(self._p(name)).st_size if self.exists(name) else None

    def remove(self, name: str) -> None:
        try:
            smbclient.remove(self._p(name))
        except OSError, smbprotocol.exceptions.SMBException:
            raise TransportError("upload_failed") from None

    def _put(self, src: Path, name: str) -> str:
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


MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".png": "image/png",
    ".mp4": "video/mp4",
    ".m4v": "video/x-m4v",
    ".mov": "video/quicktime",
    ".3gp": "video/3gpp",
    ".avi": "video/x-msvideo",
    ".mpg": "video/mpeg",
    ".mpeg": "video/mpeg",
    ".vob": "video/mpeg",
    ".mts": "video/mp2t",
    ".m2ts": "video/mp2t",
    ".wmv": "video/x-ms-wmv",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".dv": "video/x-dv",
}
VIDEO_TIMEOUT = httpx.Timeout(60, read=600)  # Immich answers when it has read all of it


class ImmichTransport(Transport):
    """`POST /api/assets` with the API key; a duplicate (Immich answers 200) counts as done."""

    def __init__(self, cfg: dict[str, Any], api_key: str | None, http: httpx.Client | None = None):
        self.http = http or httpx.Client(
            timeout=60, verify=cfg["tls_verify"], follow_redirects=False
        )
        try:  # pinned: every request goes to an address that passed the check, no redirects
            devices = outbound.pins(cfg["url"], codes=CODES)
        except JobError as e:
            self.close()
            raise TransportError(str(e)) from None
        self.headers = {"x-api-key": api_key or "", "Accept": "application/json"}
        r = None
        for self.dev in devices:  # the first address that connects stays pinned for the rest
            self.base = self.dev.base.rstrip("/")
            try:
                r = self.http.send(
                    self.dev.request(
                        self.http, "GET", f"{self.base}/api/users/me", headers=self.headers
                    )
                )
                break
            except httpx.ConnectError, httpx.ConnectTimeout:
                continue
            except httpx.HTTPError:
                break
        if r is None:
            self.close()
            raise TransportError("connect_failed")
        # only a 401 is a bad key: a key scoped to uploads gets 403 here and still uploads fine
        if r.status_code == 401:
            self.close()
            raise TransportError("auth_failed")

    def put(
        self,
        src: Path,
        name: str,
        *,
        created: str | None = None,
        ident: str = "",
        sidecar: Path | None = None,
    ) -> str:
        when = created or datetime.now(UTC).isoformat()
        fields = {
            "deviceAssetId": ident or name,
            "deviceId": "immascan",
            "fileCreatedAt": when,
            "fileModifiedAt": when,
            "filename": name,
        }
        try:
            with contextlib.ExitStack() as opened:
                mime = MIME.get(Path(name).suffix.lower(), "image/jpeg")
                files = {"assetData": (name, opened.enter_context(src.open("rb")), mime)}
                if sidecar:
                    xmp = opened.enter_context(sidecar.open("rb"))
                    files["sidecarData"] = (f"{name}.xmp", xmp, "application/xml")
                req = self.dev.request(
                    self.http,
                    "POST",
                    f"{self.base}/api/assets",
                    headers=self.headers,
                    data=fields,
                    files=files,
                    timeout=VIDEO_TIMEOUT if mime.startswith("video/") else self.http.timeout,
                )
                r = self.http.send(req)
            asset = r.json()["id"] if r.status_code in (200, 201) else None
        except httpx.HTTPError, OSError, ValueError, KeyError:
            raise TransportError("upload_failed") from None
        if not isinstance(asset, str):
            raise TransportError("upload_failed")
        return asset

    def close(self) -> None:
        self.http.close()
