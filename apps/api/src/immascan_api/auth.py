import contextlib
import hashlib
import hmac
import logging
import os
import stat
import tempfile
import threading
from collections import Counter
from collections.abc import Iterator
from math import ceil
from pathlib import Path
from time import monotonic, time
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import lowmem
from immascan_api.db import Db
from immascan_api.models import Setting

log = logging.getLogger(__name__)
COOKIE = "immascan_session"
SESSION_SECONDS = 30 * 24 * 3600
MIN_PASSWORD = 8
MAX_FAILURES, WINDOW_SECONDS = 5, 60
PASSWORD_KEY = "password_hash"
GENERATION_KEY = "session_generation"
hasher = PasswordHasher()  # argon2id with the library's current defaults


def private_file(path: Path, content: bytes) -> bytes:
    """What `path` holds; created 0600 with `content` when missing. Never logged."""
    if not path.exists():
        # complete the file before it appears under its real name; link() fails if it exists
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")  # created 0600
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(content)
            with contextlib.suppress(FileExistsError):  # another process won the race
                os.link(tmp, path)
        finally:
            os.unlink(tmp)
    if stat.S_IMODE(path.stat().st_mode) != 0o600:
        path.chmod(0o600)
        log.warning("%s had loose permissions; reset to 0600", path)
    return path.read_bytes()


def load_secret_key(path: Path) -> bytes:
    """32 random bytes, created 0600 on first start; never logged."""
    key = private_file(path, os.urandom(32))
    if len(key) != 32:
        raise RuntimeError(f"{path} must hold exactly 32 bytes; restore it or delete it to reset")
    return key


def binding(db: Session) -> str:
    """What a session is tied to: the session generation and the current password hash, so a
    logout or a password change kills every cookie issued before it."""
    gen, pw = db.get(Setting, GENERATION_KEY), db.get(Setting, PASSWORD_KEY)
    return f"{gen.value if gen else 0}:{pw.value if pw else ''}"


def _sign(key: bytes, binding: str, exp: str) -> str:
    # the prefix keeps session MACs apart from other uses of secret.key (export secrets)
    return hmac.new(key, f"session:{exp}:{binding}".encode(), hashlib.sha256).hexdigest()


def issue(key: bytes, binding: str, ttl: int = SESSION_SECONDS) -> str:
    exp = str(int(time()) + ttl)
    return f"{exp}.{_sign(key, binding, exp)}"


def valid(key: bytes, binding: str, value: str | None) -> bool:
    exp, _, sig = (value or "").partition(".")
    # ASCII only: compare_digest rejects non-ASCII str, and int() accepts digits like "²"
    if not (exp.isascii() and exp.isdigit() and sig.isascii()):
        return False
    return hmac.compare_digest(sig, _sign(key, binding, exp)) and int(exp) > time()


def csrf(request: Request) -> None:
    """Every state-changing request needs the custom header (browsers only add it via script)."""
    if (
        request.method not in {"GET", "HEAD", "OPTIONS"}
        and request.headers.get("X-ImmaScan") != "1"
    ):
        raise HTTPException(403, "csrf_header_missing")


def require_session(request: Request, db: Db) -> None:
    if not valid(request.app.state.secret_key, binding(db), request.cookies.get(COOKIE)):
        raise HTTPException(401, "not_authenticated")


ROOM_WAIT = 10.0  # seconds such a request waits for a running job; then the web asks again


@contextlib.contextmanager
def room(db: Session) -> Iterator[None]:
    """For a request that decodes a photo or loads a model. In low-memory mode (m34) the API process
    has no memory for that next to a job, nor to keep: it takes its turn and gives everything
    back, or answers 503 `app_busy`. No DB connection is held meanwhile, so load rows inside."""
    if not lowmem.active():
        yield
        return
    db.rollback()
    try:
        with lowmem.room(ROOM_WAIT, or_busy=True):
            yield
    except lowmem.Busy:
        raise HTTPException(503, "app_busy", {"Retry-After": "2"}) from None


def with_room(db: Db) -> Iterator[None]:
    """`room` as a route's dependency (after the router's `require_session`)."""
    with room(db):
        yield


_hashing = threading.Lock()
_waiting: Counter[str] = Counter()  # logins in `hash_turn`, by client IP
_waiting_guard = threading.Lock()
MAX_WAITING, MAX_WAITING_PER_IP = 8, 2


@contextlib.contextmanager
def hash_turn(ip: str) -> Iterator[None]:
    """Around a password hash. In low-memory mode argon2's 64 MB fit once: it waits for a running
    job, and those whose wait is over still go one by one. No password is needed to get here, so
    few may wait, and fewer from one address: a flood from one leaves room for the user."""
    if not lowmem.active():
        yield
        return
    with _waiting_guard:
        if _waiting[ip] >= MAX_WAITING_PER_IP or _waiting.total() >= MAX_WAITING:
            raise HTTPException(503, "app_busy", {"Retry-After": "5"})
        _waiting[ip] += 1
    try:
        with lowmem.turn(lowmem.LOGIN_WAIT), _hashing:
            yield
    finally:
        with _waiting_guard:
            _waiting[ip] -= 1
            if not _waiting[ip]:
                del _waiting[ip]


class RateLimiter:
    """Failed-login limiter per client IP.

    shortcut: in memory, one process, resets on restart; an IP that fails and never returns is
    never evicted (fine at LAN scale); behind a reverse proxy every client shares the proxy's
    IP. Upgrade when the app is exposed beyond a trusted LAN.
    """

    def __init__(self) -> None:
        self._attempts: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def start(self, ip: str) -> float:
        """Count an attempt as a failure up front, so parallel guesses cannot slip past the
        check while a slow hash runs; `forgive` takes it back on success."""
        now = monotonic()
        with self._lock:
            recent = [t for t in self._attempts.pop(ip, []) if t > now - WINDOW_SECONDS]
            if len(recent) >= MAX_FAILURES:
                self._attempts[ip] = recent
                retry = ceil(recent[0] + WINDOW_SECONDS - now)
                raise HTTPException(429, "rate_limited", {"Retry-After": str(max(retry, 1))})
            self._attempts[ip] = [*recent, now]
        return now

    def forgive(self, ip: str, stamp: float) -> None:
        with self._lock:
            if stamp in (attempts := self._attempts.get(ip, [])):
                attempts.remove(stamp)
            if not attempts:
                self._attempts.pop(ip, None)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


router = APIRouter(prefix="/api", tags=["auth"])


class Credentials(BaseModel):
    password: Annotated[str, Field(max_length=1000)]


@router.get("/setup")
def setup_state(db: Db) -> dict[str, bool]:
    return {"password_set": db.get(Setting, PASSWORD_KEY) is not None}


@router.post("/setup", status_code=204)
def setup(body: Credentials, request: Request, db: Db) -> None:
    """Sets the password once; the client logs in afterwards."""
    if len(body.password) < MIN_PASSWORD:
        raise HTTPException(422, "password_too_short")
    if db.get(Setting, PASSWORD_KEY) is not None:
        raise HTTPException(409, "password_already_set")
    # ends the read: no connection is held while waiting, and a job may write meanwhile, after
    # which SQLite refuses a write in the old transaction
    db.rollback()
    with hash_turn(client_ip(request)):
        hashed = hasher.hash(body.password)
    db.add(Setting(key=PASSWORD_KEY, value=hashed))
    try:
        db.commit()
    except IntegrityError, OperationalError:
        # a concurrent setup won: the primary key clashes, or SQLite says "database is locked"
        # because our read snapshot went stale. Anything else is a real error.
        db.rollback()
        if db.get(Setting, PASSWORD_KEY) is None:
            raise
        raise HTTPException(409, "password_already_set") from None


@router.post("/login", status_code=204)
def login(body: Credentials, request: Request, response: Response, db: Db) -> None:
    ip = client_ip(request)
    limiter: RateLimiter = request.app.state.limiter
    stamp = limiter.start(ip)
    row = db.get(Setting, PASSWORD_KEY)
    stored = row.value if row else None
    db.rollback()  # no connection is held while waiting
    try:
        if stored is None:
            raise VerifyMismatchError
        try:
            with hash_turn(ip):
                hasher.verify(stored, body.password)
        except HTTPException:  # turned away: no guess was checked
            limiter.forgive(ip, stamp)
            raise
    except VerifyMismatchError:
        raise HTTPException(401, "invalid_password") from None
    limiter.forgive(ip, stamp)
    response.set_cookie(
        COOKIE,
        issue(request.app.state.secret_key, binding(db)),
        max_age=SESSION_SECONDS,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
    )


@router.get("/session", dependencies=[Depends(require_session)])
def session_state() -> dict[str, bool]:
    return {"authenticated": True}


@router.post("/logout", status_code=204, dependencies=[Depends(require_session)])
def logout(response: Response, db: Db) -> None:
    """Bumps the session generation, so every cookie issued so far stops working."""
    gen = db.get(Setting, GENERATION_KEY)
    if gen is None:
        db.add(Setting(key=GENERATION_KEY, value=1))
    else:
        gen.value += 1
    db.commit()
    response.delete_cookie(COOKIE, httponly=True, samesite="strict")
