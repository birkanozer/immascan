"""A minimal in-process SFTP server (password or public key auth, one root dir) for transport
tests."""

import contextlib
import os
import socket
import threading
from pathlib import Path
from typing import Any

import paramiko

USER, PASSWORD = "scanner", "pw-123"  # leak-scan: allow (test-only fake)


class _Auth(paramiko.ServerInterface):
    def __init__(self, authorized: bytes | None) -> None:
        self.authorized = authorized  # the public key blob that may log in, if any

    def check_channel_request(self, kind: str, chanid: int) -> int:
        return paramiko.OPEN_SUCCEEDED

    def check_auth_password(self, username: str, password: str) -> int:
        ok = (username, password) == (USER, PASSWORD)
        return paramiko.AUTH_SUCCESSFUL if ok else paramiko.AUTH_FAILED

    def check_auth_publickey(self, username: str, key: paramiko.PKey) -> int:
        ok = username == USER and key.asbytes() == self.authorized
        return paramiko.AUTH_SUCCESSFUL if ok else paramiko.AUTH_FAILED

    def get_allowed_auths(self, username: str) -> str:
        return "password,publickey"


class _Handle(paramiko.SFTPHandle):
    def __init__(self, f: Any, flags: int = 0) -> None:
        super().__init__(flags)
        self.readfile = self.writefile = f

    def stat(self) -> Any:
        return paramiko.SFTPAttributes.from_stat(os.fstat(self.writefile.fileno()))


def _files(root: Path) -> type[paramiko.SFTPServerInterface]:
    def real(p: str) -> str:
        return str(root / p.lstrip("/"))

    class Files(paramiko.SFTPServerInterface):
        def stat(self, path: str) -> Any:
            try:
                return paramiko.SFTPAttributes.from_stat(os.stat(real(path)))
            except OSError as e:
                return paramiko.SFTPServer.convert_errno(e.errno or 0)

        lstat = stat

        def open(self, path: str, flags: int, attr: Any) -> Any:
            mode = "r+b" if flags & os.O_RDWR else "wb" if flags & os.O_WRONLY else "rb"
            if flags & os.O_CREAT and not os.path.exists(real(path)):
                mode = "w+b" if flags & os.O_RDWR else "wb"
            try:
                return _Handle(open(real(path), mode))
            except OSError as e:
                return paramiko.SFTPServer.convert_errno(e.errno or 0)

        def mkdir(self, path: str, attr: Any) -> int:
            os.mkdir(real(path))
            return paramiko.SFTP_OK

        def remove(self, path: str) -> int:
            os.remove(real(path))
            return paramiko.SFTP_OK

        def rename(self, oldpath: str, newpath: str) -> int:
            os.rename(real(oldpath), real(newpath))
            return paramiko.SFTP_OK

        def list_folder(self, path: str) -> Any:
            return [
                paramiko.SFTPAttributes.from_stat(os.stat(f), f.name)
                for f in Path(real(path)).iterdir()
            ]

    return Files


class SftpServer:
    def __init__(self, root: Path, authorized: bytes | None = None) -> None:
        self.key = paramiko.ECDSAKey.generate(bits=256)
        self.authorized = authorized
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port: int = self.sock.getsockname()[1]
        self.files = _files(root)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            t = paramiko.Transport(conn)
            t.add_server_key(self.key)
            t.set_subsystem_handler("sftp", paramiko.SFTPServer, self.files)
            # a client that only pins the host key hangs up before authenticating
            with contextlib.suppress(paramiko.SSHException, OSError, EOFError):
                t.start_server(server=_Auth(self.authorized))

    def close(self) -> None:
        self.sock.close()
