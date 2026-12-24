"""Disc readers (m35): the server's own drive and paired computers. An agent connects out to us,
polls what is wanted and sends sectors (`discs.py`); it can do nothing else here. Pairing trades a
one-time code for a random key, of which only the sha256 is kept; the key is never logged."""

import hashlib
import hmac
import ipaddress
import secrets
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api.auth import RateLimiter, private_file, require_session
from immascan_api.db import Db, now
from immascan_api.disc_store import lock
from immascan_api.models import Agent, Disc, Job, JobStatus
from immascan_api.outbound import LAN

PROTOCOL = 1
ONLINE_SECONDS = 15
CODE_CHARS = "23456789ABCDEFGHJKMNPQRSTVWXYZ"  # nothing that reads like another character
CODE_LENGTH, CODE_SECONDS, CODE_TRIES = 8, 600, 5
# private ranges, loopback and 100.64.0.0/10 (Tailscale)
LOCAL = [*LAN, *(ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128", "100.64.0.0/10"))]

Text = Annotated[str, Field(max_length=200)]


class DriveIn(BaseModel):
    id: Text
    model: Text
    state: Literal["empty", "loading", "ready", "reading", "encrypted", "unsupported", "error"]
    disc_id: Text | None = None
    pass_: int | None = Field(default=None, alias="pass")
    lba: int | None = None
    bytes_per_s: Annotated[float, Field(allow_inf_nan=False)] | None = None
    error: Text | None = None


# (agent, drive) -> records that the disc in it was compared with and is not; in memory, like `Live`
rejected: dict[tuple[str, str], set[str]] = {}
# (agent, drive) -> the record of the disc in it, and how the reader described that disc
# (`discs.DiscInfo`); in memory too, so after a restart `poll` asks for it again
seen: dict[tuple[str, str], tuple[str, Any]] = {}


@dataclass
class Live:
    """An agent's last poll. Memory only: a status is worth no write to an SD card."""

    seen: float  # time.monotonic()
    seen_at: str
    outdated: bool = False
    drives: list[DriveIn] = field(default_factory=list)
    films: bool = False  # it can read the films of a Video CD

    @property
    def online(self) -> bool:
        return monotonic() - self.seen <= ONLINE_SECONDS


class Pairing:
    """The one open pairing code. shortcut: in memory of the one API process, like `Live` and the
    disc locks (`disc_store.lock`); move them to the DB if the API ever runs several."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._code: str | None = None
        self._until = 0.0
        self._tries = 0

    def new(self) -> str:
        code = "".join(secrets.choice(CODE_CHARS) for _ in range(CODE_LENGTH))
        with self._lock:
            self._code, self._until, self._tries = code, monotonic() + CODE_SECONDS, 0
        return code

    def redeem(self, code: str) -> bool:
        """True once for the right code; CODE_TRIES wrong ones or its age end it."""
        given = "".join(c for c in code.upper() if c.isalnum())
        with self._lock:
            if self._code is None or monotonic() > self._until:
                return False
            ok = hmac.compare_digest(given.encode(), self._code.encode())
            self._tries += 1
            if ok or self._tries >= CODE_TRIES:
                self._code = None
            return ok


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def provision(engine: Engine, data: Path) -> None:
    """At start: the key file the server's own reader mounts, and its row."""
    folder = data / "ripper"
    folder.mkdir(parents=True, exist_ok=True)
    key = private_file(folder / "key", secrets.token_urlsafe(32).encode()).decode().strip()
    if len(key) < 32:  # an empty file would let an empty key in
        raise RuntimeError(f"{folder / 'key'} holds no key; delete it to get a new one")
    with Session(engine) as db, db.begin():
        agent = db.scalar(select(Agent).where(Agent.builtin))
        if agent is None:
            agent = Agent(name="Server", host="", builtin=True, version="")
            db.add(agent)
        agent.key_hash = key_hash(key)


def is_local(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in n for n in LOCAL)


def require_local(request: Request) -> None:
    """The peer and, behind a proxy that is not trusted, every address it says it forwards for."""
    # a forged header can only make this stricter; the agent's key is the real authentication
    peer = request.client.host if request.client else ""
    forwarded = request.headers.getlist("X-Forwarded-For")
    if not all(is_local(a) for a in [peer, *(a for h in forwarded for a in h.split(","))]):
        raise HTTPException(403, "agent_not_local")


def require_agent(
    request: Request, db: Db, _: Annotated[None, Depends(require_local)] = None
) -> Agent:
    scheme, _sep, key = request.headers.get("Authorization", "").partition(" ")
    agent = (
        db.scalar(select(Agent).where(Agent.key_hash == key_hash(key.strip())))
        if scheme.lower() == "bearer"
        else None
    )
    if agent is None:
        raise HTTPException(401, "agent_unknown")
    return agent


AgentDep = Annotated[Agent, Depends(require_agent)]
agent_router = APIRouter(prefix="/api/agent", tags=["agent"], dependencies=[Depends(require_agent)])
pair_router = APIRouter(prefix="/api/agent", tags=["agent"], dependencies=[Depends(require_local)])
router = APIRouter(prefix="/api/agents", tags=["agents"], dependencies=[Depends(require_session)])


class PairIn(BaseModel):
    code: Text
    host: Text
    version: Text
    protocol: int


class PairOut(BaseModel):
    key: str
    name: str


@pair_router.post("/pair")
def pair(body: PairIn, request: Request, db: Db) -> PairOut:
    if body.protocol != PROTOCOL:
        raise HTTPException(426, "agent_outdated")
    ip = request.client.host if request.client else "unknown"
    limiter: RateLimiter = request.app.state.limiter
    stamp = limiter.start(ip)
    pairing: Pairing = request.app.state.pairing
    if not pairing.redeem(body.code):
        raise HTTPException(403, "pairing_code_invalid")
    limiter.forgive(ip, stamp)
    key = secrets.token_urlsafe(32)
    host = "".join(c for c in body.host if c.isprintable()).strip() or "?"
    db.add(Agent(name=host, host=host, key_hash=key_hash(key), version=body.version))
    db.commit()
    return PairOut(key=key, name=host)


class PollIn(BaseModel):
    protocol: int
    version: Text
    drives: Annotated[list[DriveIn], Field(max_length=16)]
    films: bool = False


class Want(BaseModel):
    drive: str
    disc_id: str
    mode: Literal["read", "retry"]
    run: str


class PollOut(BaseModel):
    want: list[Want]
    poll_s: int
    # disc ids that the agent reported and that were deleted, or that this process has no
    # description of: the agent identifies the discs again
    gone: list[str]


def known(db: Session, drives: list[DriveIn]) -> set[str]:
    """The disc ids in these drives that have a record."""
    return set(db.scalars(select(Disc.id).where(Disc.id.in_({d.disc_id for d in drives}))))


@agent_router.post("/poll")
def poll(body: PollIn, request: Request, agent: AgentDep, db: Db) -> PollOut:
    outdated = body.protocol != PROTOCOL
    request.app.state.agents[agent.id] = Live(monotonic(), now(), outdated, body.drives, body.films)
    if agent.version != body.version:
        agent.version = body.version
        db.commit()
    if outdated:
        raise HTTPException(426, "agent_outdated")
    for drive in body.drives:
        if drive.state in ("empty", "loading"):  # the next disc may well be one of them
            rejected.pop((agent.id, drive.id), None)
    want = [
        Want(drive=d.want_drive or "", disc_id=d.id, mode=d.want, run=d.run or "")  # type: ignore[arg-type]
        for d in db.scalars(
            select(Disc)
            .where(Disc.want_agent == agent.id, Disc.want.is_not(None))
            .order_by(Disc.id)
        )
    ]
    # an agent takes the first one of a drive: a disc that waits must not hide the one that is in
    here = {(d.id, d.disc_id) for d in body.drives}
    want.sort(key=lambda w: (w.drive, w.disc_id) not in here)
    busy = want or any(d.state == "reading" for d in body.drives)
    there = known(db, body.drives)
    gone = {
        d.disc_id
        for d in body.drives
        if d.disc_id
        and (
            d.disc_id not in there
            or (d.state == "ready" and seen.get((agent.id, d.id), ("",))[0] != d.disc_id)
        )
    }
    return PollOut(want=want, poll_s=1 if busy else 5, gone=sorted(gone))


def queue_index(db: Session, disc: Disc) -> None:
    """One waiting job covers every change made before it starts."""
    waiting = select(Job.id).where(
        Job.kind == "disc_index",
        Job.status == JobStatus.QUEUED,
        Job.payload["disc_id"].as_string() == disc.id,
    )
    if db.scalar(waiting) is None:
        db.add(Job(kind="disc_index", payload={"disc_id": disc.id}))


def end_read(db: Session, disc: Disc, error: str | None = None) -> None:
    """Nothing is wanted of the disc any more; index what there is. Call it inside the disc's
    lock; does not commit."""
    disc.want, disc.last_error, disc.last_read_at = None, error, now()
    queue_index(db, disc)


class DriveOut(BaseModel):
    id: str
    model: str
    state: str
    disc_id: str | None
    error: str | None
    films: bool  # its reader can read the films of a Video CD


class AgentOut(BaseModel):
    id: str
    name: str
    online: bool
    outdated: bool
    builtin: bool
    last_seen: str | None
    drives: list[DriveOut]


class AgentsOut(BaseModel):
    items: list[AgentOut]


def agents_out(db: Session, live: dict[str, Live]) -> list[AgentOut]:
    there = known(db, [d for a in live.values() for d in a.drives])
    out = []
    for a in db.scalars(select(Agent).order_by(Agent.builtin.desc(), Agent.id)):
        now_ = live.get(a.id)
        out.append(
            AgentOut(
                id=a.id,
                name=a.name,
                online=now_ is not None and now_.online,
                outdated=now_ is not None and now_.outdated,
                builtin=a.builtin,
                last_seen=now_.seen_at if now_ else None,
                drives=[
                    DriveOut(
                        id=d.id,
                        model=d.model,
                        state=d.state,
                        disc_id=d.disc_id if d.disc_id in there else None,
                        error=d.error,
                        films=now_ is not None and now_.films,
                    )
                    for d in (now_.drives if now_ else [])
                ],
            )
        )
    return out


@router.get("")
def list_agents(request: Request, db: Db) -> AgentsOut:
    return AgentsOut(items=agents_out(db, request.app.state.agents))


class CodeOut(BaseModel):
    code: str
    expires_at: str


@router.post("/code")
def new_code(request: Request) -> CodeOut:
    """A pairing code, valid once for ten minutes; it replaces an earlier one."""
    until = datetime.now(UTC) + timedelta(seconds=CODE_SECONDS)
    return CodeOut(code=request.app.state.pairing.new(), expires_at=until.isoformat())


class AgentPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: Annotated[str, Field(min_length=1, max_length=200)]


def _get(db: Session, agent_id: str) -> Agent:
    if (agent := db.get(Agent, agent_id)) is None:
        raise HTTPException(404, "agent_not_found")
    return agent


@router.patch("/{agent_id}")
def rename(agent_id: str, body: AgentPatch, request: Request, db: Db) -> AgentOut:
    _get(db, agent_id).name = body.name
    db.commit()
    return next(a for a in agents_out(db, request.app.state.agents) if a.id == agent_id)


@router.delete("/{agent_id}", status_code=204)
def revoke(agent_id: str, request: Request, db: Db) -> None:
    """The agent's key stops working at once. What it was reading is stopped and kept."""
    agent = _get(db, agent_id)
    if agent.builtin:  # its key file would bring it back at the next start
        raise HTTPException(409, "agent_builtin")
    db.delete(agent)  # first: no new read can be asked of it
    db.commit()
    request.app.state.agents.pop(agent_id, None)
    for disc_id in list(
        db.scalars(select(Disc.id).where(Disc.want.is_not(None), Disc.want_agent.is_(None)))
    ):
        with lock(disc_id):
            db.rollback()
            disc = db.get(Disc, disc_id)
            if disc and disc.want and disc.want_agent is None:
                end_read(db, disc)
                db.commit()
