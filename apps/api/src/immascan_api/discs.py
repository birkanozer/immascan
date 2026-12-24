"""Discs (m35): what a reader finds in its drives, the sectors it sends, and the user's side of it.

Which disc it is comes from its table of contents and volume descriptors. Two discs can share those,
and a drive may fail to read the descriptors (`_match`), so before it adds to an image the reader
compares up to three good ranges (`map`), and on a `mismatch` gets another record. The API stores
what it wants of a disc; the reader follows when it polls (`agents.py`)."""

import contextlib
import errno
import hashlib
import json
import logging
import threading
from collections.abc import Iterator
from itertools import chain, count
from pathlib import Path
from time import monotonic
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from immascan_api import disc_store
from immascan_api.agents import (
    AgentDep,
    AgentOut,
    Live,
    Text,
    agents_out,
    end_read,
    queue_index,
    rejected,
    require_agent,
    seen,
)
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, new_id
from immascan_api.disc_store import FILM, SECTOR
from immascan_api.models import Disc, Job, JobStatus

log = logging.getLogger(__name__)
CHUNK_SECTORS = 2048
LATE_SECONDS = 60  # after a stop, for what the reader still holds
START_FREE, CHUNK_FREE = 1 << 30, 512 << 20  # disk space left over for everything else
_creating = threading.Lock()  # disc records; taken inside a disc's lock, never around one

agent_router = APIRouter(
    prefix="/api/agent/discs", tags=["agent"], dependencies=[Depends(require_agent)]
)
router = APIRouter(prefix="/api/discs", tags=["discs"], dependencies=[Depends(require_session)])

Lba = Annotated[int, Field(ge=0, le=1 << 32)]


class DiscSession(BaseModel):
    first_lba: Lba


class Track(BaseModel):
    n: Lba
    lba: Lba
    sectors: Lba
    kind: Literal["data", "audio", "video_cd"]


class DiscInfo(BaseModel):
    media: Literal["cd", "dvd"]
    sector_bytes: Literal[2048]
    sectors: Annotated[int, Field(ge=1, le=1 << 23)]
    label: Text | None = None
    sessions: Annotated[list[DiscSession], Field(max_length=255)]
    tracks: Annotated[list[Track], Field(max_length=255)]
    volume_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None
    encrypted: bool = False


def toc(info: DiscInfo) -> dict[str, Any]:
    """What every drive reads the same. A video CD track is only told from a data track by a
    sector that may be damaged."""
    doc = info.model_dump(include={"media", "sectors", "sessions", "tracks"})
    for t in doc["tracks"]:
        t["kind"] = "data" if t["kind"] == "video_cd" else t["kind"]
    return doc


def identity(info: DiscInfo) -> str:
    doc = toc(info) | {"volume_sha256": info.volume_sha256}
    return hashlib.sha256(
        json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


# In memory of the one API process, like `agents.Live`; a restart loses a late chunk that the next
# read of the disc brings again.
_late: dict[str, tuple[str, str, float]] = {}  # stopped disc -> agent, run, until (monotonic)


def _data() -> Path:
    return Settings.from_env().data


def _get(db: Session, disc_id: str) -> Disc:
    """The disc as it is now, not as this request first saw it: call it inside the disc's lock."""
    db.rollback()
    if (disc := db.get(Disc, disc_id)) is None:
        raise HTTPException(404, "disc_not_found")
    return disc


def open_jobs(db: Session, disc_id: str) -> set[str]:
    """The kinds of the disc's jobs that wait or run."""
    stmt = select(Job.kind).where(
        Job.kind.in_(("disc_index", "disc_hash", "disc_import")),
        Job.payload["disc_id"].as_string() == disc_id,
        Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
    )
    return set(db.scalars(stmt))


def _not_importing(db: Session, disc_id: str) -> None:
    """Inside the disc's lock, as an import starts there."""
    if "disc_import" in open_jobs(db, disc_id):
        raise HTTPException(409, "disc_importing")


def _sending(db: Session, disc_id: str, agent_id: str) -> Disc:
    """The disc, if sectors of it are taken from this agent: it reads it, or was stopped just now
    and has not posted `finish` yet."""
    disc = _get(db, disc_id)
    if disc.want:
        ok = disc.want_agent == agent_id
    else:
        agent, _run, until = _late.get(disc_id, ("", "", 0.0))
        ok = agent == agent_id and monotonic() <= until
    if not ok:
        raise HTTPException(409, "disc_not_wanted")
    return disc


def _free_identity(db: Session, ident: str) -> str:
    """`ident`, or with ":2", ":3"… when other discs have it."""
    taken = set(db.scalars(select(Disc.identity).where(Disc.identity.startswith(ident))))
    names = chain([ident], (f"{ident}:{n}" for n in count(2)))
    return next(n for n in names if n not in taken)


def _match(db: Session, info: DiscInfo, reader: tuple[str, str]) -> Disc:
    """The record of the disc in this (agent, drive), made if there is none; inside `_creating`.
    Same volume hash first. Else, if one side could not read it, a record with the same table of
    contents, but only one with ranges to compare, and no guess between several. Never one that
    this disc was compared with already."""
    not_these = rejected.get(reader, set())
    alike = [
        d
        for d in db.scalars(
            select(Disc)
            .where(Disc.media == info.media, Disc.sectors == info.sectors)
            .order_by(Disc.id)
        )
        if d.id not in not_these and toc(DiscInfo.model_validate(d.info)) == toc(info)
    ]
    exact = [d for d in alike if d.info["volume_sha256"] == info.volume_sha256]
    last_here = [d for d in exact if (d.want_agent, d.want_drive) == reader]
    disc = next(iter(last_here or exact), None)
    if disc is None:
        maybe = [
            d
            for d in alike
            if None in (d.info["volume_sha256"], info.volume_sha256) and _comparable(d)
        ]
        if len(maybe) > 1:
            maybe = [d for d in maybe if (d.want_agent, d.want_drive) == reader]
        disc = maybe[0] if len(maybe) == 1 else None
    if disc is None:
        disc = _new_disc(info, _free_identity(db, identity(info)))
        db.add(disc)
        db.commit()
    seen[reader] = (disc.id, info)
    return disc


def _comparable(disc: Disc) -> bool:
    try:
        m = disc_store.load_map(_data(), disc.id, disc.sectors)
    except ValueError:
        return False
    return bool(disc_store.check_ranges(_data(), disc.id, m, disc.info["tracks"]))


def _description(disc_id: str, agent_id: str | None, drive: str | None) -> DiscInfo | None:
    """How this reader described the disc; None when it has not done so since the API started."""
    known_as, info = seen.get((agent_id or "", drive or ""), ("", None))
    return info if known_as == disc_id else None


def _confirm(db: Session, disc: Disc) -> None:
    """The reader writes, so it compared the disc: keep a volume hash the record lacks. Not
    earlier, or a look-alike would leave its own on it. Inside the disc's lock."""
    info = _description(disc.id, disc.want_agent, disc.want_drive)
    if info is None or not info.volume_sha256:
        return
    if disc.info["volume_sha256"] is None:
        with _creating:
            disc.identity = _free_identity(db, identity(info))
            disc.info = disc.info | {"volume_sha256": info.volume_sha256}
            disc.label = disc.label or _label(info)
            db.commit()


def _label(info: DiscInfo) -> str | None:
    return "".join(c for c in info.label or "" if c.isprintable()).strip() or None


def _new_disc(info: DiscInfo, ident: str) -> Disc:
    doc = info.model_dump()
    if doc["tracks"] and doc["tracks"][0]["kind"] == "video_cd":
        doc["tracks"][0]["kind"] = "data"  # it has the files of a Video CD, never a film
    return Disc(
        identity=ident,
        label=_label(info),
        media=info.media,
        info=doc,
        sector_bytes=info.sector_bytes,
        sectors=info.sectors,
    )


def _begin(
    db: Session, disc: Disc, mode: str, live: Live | None, agent_id: str, drive: str
) -> bool:
    """Want `disc` from this drive; False when the disk has no room for what is left of it."""
    data, info = _data(), disc.info
    if disc_store.image(data, disc.id).exists():
        m = disc_store.load_map(data, disc.id, disc.sectors)
    else:
        m = disc_store.SectorMap(disc.sectors)  # what a map without its image says is lost
    view = _description(disc.id, agent_id, drive)

    def empty(track: dict[str, Any]) -> bool:
        return track != info["tracks"][0] and not disc_store.holds_content(data, disc.id, m, track)

    taken = _films(disc)
    # films that readers gave as zeros. Is there more in them, or are they the first track, which
    # has the files, then the disc stays without films
    old_films = [t for t in disc_store.film_tracks(info) if t not in taken]
    films = bool(taken) or bool(live and live.films and all(map(empty, old_films)))
    if view:
        # the reader sends zeros for the video CD tracks it sees, and the index must know. Never
        # back to data: a marker that was read once does not go away. But its word alone does not
        # turn data that was read into a film
        tracks = [
            old | {"kind": "video_cd"}
            if new.kind == "video_cd" and old["kind"] == "data" and empty(old)
            else old
            for old, new in zip(info["tracks"], view.tracks, strict=True)
        ]
        info = info | {"tracks": tracks}
        reader_films = [t.lba for t in view.tracks if t.kind == "video_cd"]
        if reader_films or disc_store.film_tracks(info):
            info = info | {"reader_films": reader_films}  # for `_seen_as` after a restart
    left = 0
    if films and (tracks := disc_store.film_tracks(info)):
        info = info | {"films": True}
        for t in tracks:
            if t["sectors"]:
                if t not in taken:
                    m.forget(t["lba"], t["sectors"])  # the one time that good becomes unread
                left += sum(n for _, n in m.missing(t["lba"], t["sectors"]))
    if mode == "retry":
        m.retry()
    space = (disc.sectors - m.count("good") - left) * SECTOR + left * FILM
    if disc_store.free(data) < space + START_FREE:
        return False
    disc_store.prepare(data, disc.id, info, disc.sectors, m)
    disc.info = info
    disc.want, disc.want_agent, disc.want_drive = mode, agent_id, drive
    disc.run, disc.last_error = new_id(), None
    _late.pop(disc.id, None)
    return True


class DiscIn(BaseModel):
    drive: Text
    info: DiscInfo


class DiscId(BaseModel):
    disc_id: str


@agent_router.post("")
def identify(body: DiscIn, agent: AgentDep, db: Db) -> DiscId:
    with _creating:
        return DiscId(disc_id=_match(db, body.info, (agent.id, body.drive)).id)


class MapOut(BaseModel):
    v: int
    sector_bytes: int
    sectors: int
    ranges: list[tuple[int, int, str]]
    check: list[dict[str, int | str]]
    # null: nothing but `check` can tell that it is the same disc
    volume_sha256: str | None
    films: bool  # the film tracks are wanted by `put_films`, not as zeros


@agent_router.get("/{disc_id}/map")
def get_map(disc_id: str, db: Db) -> MapOut:
    disc = _get(db, disc_id)
    m = disc_store.load_map(_data(), disc_id, disc.sectors)
    check = disc_store.check_ranges(_data(), disc_id, m, disc.info["tracks"])
    films = disc_store.films(disc.info) == "taken"
    return MapOut(**m.json(), check=check, volume_sha256=disc.info["volume_sha256"], films=films)


@agent_router.post("/{disc_id}/mismatch")
def mismatch(disc_id: str, body: DiscIn, request: Request, agent: AgentDep, db: Db) -> DiscId:
    """The disc in the drive is not this one after all: another record, which takes over what was
    wanted. This one keeps its image as it is."""
    here = (agent.id, body.drive)
    live: Live | None = request.app.state.agents.get(agent.id)
    with disc_store.lock(disc_id):
        disc = _get(db, disc_id)
        if toc(DiscInfo.model_validate(disc.info)) != toc(body.info):
            raise HTTPException(422, "disc_info_invalid")
        mode = None
        if (disc.want_agent, disc.want_drive) == here:
            if mode := disc.want:
                end_read(db, disc)
            disc.want_agent = disc.want_drive = None  # or `_match` would prefer it again
        db.commit()
        with _creating:
            rejected.setdefault(here, set()).add(disc_id)
            other_id = _match(db, body.info, here).id
    with disc_store.lock(other_id):
        other = _get(db, other_id)
        if other.want is None:
            other.want_agent, other.want_drive = here
            if mode and not _begin(db, other, mode, live, *here):
                other.last_error = "disk_full"
            db.commit()
    return DiscId(disc_id=other_id)


def _taken(db: Session, disc: Disc) -> None:
    """After sectors or marks were stored."""
    _confirm(db, disc)
    if disc.want is None:  # they came after the stop, and maybe after its index
        queue_index(db, disc)
        db.commit()


@contextlib.contextmanager
def _room(db: Session, disc: Disc) -> Iterator[None]:
    """Around a write to the disc's files: a full disk ends the read, image and map stay valid."""
    try:
        if disc_store.free(_data()) < CHUNK_FREE:
            raise OSError(errno.ENOSPC, "low disk space")
        yield
    except OSError as e:
        if e.errno not in (errno.ENOSPC, errno.EDQUOT):
            raise
        _late.pop(disc.id, None)
        end_read(db, disc, "disk_full")
        db.commit()
        raise HTTPException(507, "disk_full") from None


def _store(
    db: Session, disc_id: str, agent_id: str, lba: int, body: bytearray, sha: str, unit: int
) -> None:
    if not body or len(body) % unit or hashlib.sha256(body).hexdigest() != sha:
        raise HTTPException(422, "chunk_invalid")
    count = len(body) // unit
    with disc_store.lock(disc_id):
        disc = _sending(db, disc_id, agent_id)
        films, disputed = _films(disc), _disputed(disc)
        if unit == FILM:
            places = [*films, *disputed]
            ok = any(t["lba"] <= lba and lba + count <= t["lba"] + t["sectors"] for t in places)
        else:
            ok = 0 <= lba <= disc.sectors - count
        if not ok:
            raise HTTPException(422, "chunk_invalid")
        # a reader that knows nothing of films sends zeros for them
        dropped = disputed if unit == FILM else [*films, *disputed]
        parts = _without(dropped, [(lba, count)])
        with _room(db, disc):
            for start, n in parts:
                at = (start - lba) * unit
                piece = body if n == count else body[at : at + n * unit]
                disc_store.write(_data(), disc_id, disc.sectors, start, piece, unit)
        _taken(db, disc)


def _films(disc: Disc) -> list[dict[str, Any]]:
    """The film tracks, if they are taken."""
    return disc_store.film_tracks(disc.info) if disc.info.get("films") else []


def _without(tracks: list[dict[str, Any]], parts: list[tuple[int, int]]) -> list[tuple[int, int]]:
    for t in tracks:
        parts = [p for r in parts for p in disc_store.outside(*r, t)]
    return parts


async def _put(
    disc_id: str, lba: int, request: Request, agent_id: str, db: Session, unit: int
) -> None:
    await run_in_threadpool(_sending, db, disc_id, agent_id)  # before the body is read
    body = bytearray()
    try:
        async for piece in request.stream():
            body += piece
            if len(body) > CHUNK_SECTORS * SECTOR:
                raise HTTPException(422, "chunk_invalid")
    except ClientDisconnect:
        raise HTTPException(422, "chunk_invalid") from None
    sha = request.headers.get("X-Sha256", "")
    await run_in_threadpool(_store, db, disc_id, agent_id, lba, body, sha, unit)


@agent_router.put("/{disc_id}/sectors/{lba}", status_code=204)
async def put_sectors(disc_id: str, lba: int, request: Request, agent: AgentDep, db: Db) -> None:
    await _put(disc_id, lba, request, agent.id, db, SECTOR)


@agent_router.put("/{disc_id}/films/{lba}", status_code=204)
async def put_films(disc_id: str, lba: int, request: Request, agent: AgentDep, db: Db) -> None:
    """Sectors of one film track, 2324 bytes each."""
    await _put(disc_id, lba, request, agent.id, db, FILM)


class MarksIn(BaseModel):
    ranges: Annotated[
        list[tuple[int, int, Literal["skipped", "bad"]]], Field(min_length=1, max_length=10_000)
    ]


@agent_router.post("/{disc_id}/marks", status_code=204)
def post_marks(disc_id: str, body: MarksIn, request: Request, agent: AgentDep, db: Db) -> None:
    agent_id = agent.id
    live: Live | None = request.app.state.agents.get(agent_id)
    with disc_store.lock(disc_id):
        disc = _sending(db, disc_id, agent_id)
        if not all(n > 0 and 0 <= lba <= disc.sectors - n for lba, n, _ in body.ranges):
            raise HTTPException(422, "chunk_invalid")
        blind = [*_blind(disc, live), *_disputed(disc)]
        ranges = [(*p, s) for lba, n, s in body.ranges for p in _without(blind, [(lba, n)])]
        with _room(db, disc):
            disc_store.mark(_data(), disc_id, disc.sectors, ranges)
        _taken(db, disc)


def _seen_as(disc: Disc, film: bool) -> set[int]:
    """Where the tracks start that the disc's reader takes for films, or does not."""
    films: list[int] | None = disc.info.get("reader_films")
    if view := _description(disc.id, disc.want_agent, disc.want_drive):
        films = [t.lba for t in view.tracks if t.kind == "video_cd"]
    if films is None:
        return set()
    return {t["lba"] for t in disc.info["tracks"] if (t["lba"] in films) == film}


def _blind(disc: Disc, live: Live | None) -> list[dict[str, Any]]:
    """The films that this reader surely does not read as such: it cannot, or takes them for data,
    which fails. That says nothing about their sectors."""
    films = _films(disc)
    if live and not live.films:
        return films
    data = _seen_as(disc, film=False)
    return [t for t in films if t["lba"] in data]


def _disputed(disc: Disc) -> list[dict[str, Any]]:
    """The other way round: data tracks that this reader takes for films (`_begin`). Its zeros
    would count as whole files."""
    films = _seen_as(disc, film=True)
    return [t for t in disc.info["tracks"] if t["kind"] == "data" and t["lba"] in films]


def _films_left_out(disc: Disc, live: Live | None) -> bool:
    """This reader can read films, and ended well, but there are some that it did not read: it did
    not see them when it began, or the image has other data in their place (`_begin`)."""
    if not (live and live.films):
        return False  # the page asks for a newer one
    if disc_store.films(disc.info) == "missing" or _disputed(disc):
        return True
    if not _films(disc):
        return False
    try:
        m = disc_store.load_map(_data(), disc.id, disc.sectors)
    except ValueError:
        return False  # the read must end in any case; the index says what is wrong
    # a read that ends well leaves nothing else open
    return m.count("good") + m.count("bad") < disc.sectors


class FinishIn(BaseModel):
    run: Text
    outcome: Literal["done", "no_medium", "drive_error"]


@agent_router.post("/{disc_id}/finish", status_code=204)
def finish(disc_id: str, body: FinishIn, request: Request, agent: AgentDep, db: Db) -> None:
    agent_id = agent.id
    live: Live | None = request.app.state.agents.get(agent_id)
    with disc_store.lock(disc_id):
        disc = _get(db, disc_id)
        if _late.get(disc_id, ("", ""))[:2] == (agent_id, body.run):
            del _late[disc_id]  # the stop is complete
        # a run the user stopped or replaced meanwhile has nothing to say any more
        if disc.want and (disc.want_agent, disc.run) == (agent_id, body.run):
            error: str | None = body.outcome
            if body.outcome == "done":
                _confirm(db, disc)
                error = "films_not_read" if _films_left_out(disc, live) else None
            end_read(db, disc, error)
            db.commit()


class Progress(BaseModel):
    agent_id: str
    drive: str
    pass_: int | None = Field(serialization_alias="pass")
    lba: int | None
    bytes_per_s: int | None


class Counts(BaseModel):
    photo: int = 0
    video: int = 0
    other: int = 0
    damaged: int = 0  # with the lost ones
    lost: int = 0  # nothing of the file could be read


class DiscOut(BaseModel):
    id: str
    label: str | None
    media: str
    bytes: int
    good_bytes: int
    bad_bytes: int
    state: Literal["new", "reading", "waiting", "stopped", "done"]
    last_error: str | None
    last_read_at: str | None
    strip: list[str]
    progress: Progress | None
    image_bytes: int
    skipped_tracks: int  # sound
    films: Literal["none", "missing", "taken"]  # of a Video CD; `missing`: there, not taken
    counts: Counts
    warnings: list[str]
    indexing: bool


class DiscsOut(BaseModel):
    agents: list[AgentOut]
    discs: list[DiscOut]
    free_bytes: int
    images_bytes: int


def _progress(disc: Disc, live: dict[str, Live]) -> Progress | None:
    """None when the reader, or the disc, is not where the read was asked for."""
    reader = live.get(disc.want_agent or "")
    if reader is None or not reader.online or reader.outdated:
        return None
    for d in reader.drives:
        if (d.id, d.disc_id) == (disc.want_drive, disc.id):
            speed = None if d.bytes_per_s is None else int(d.bytes_per_s)
            return Progress(
                agent_id=disc.want_agent or "",
                drive=d.id,
                pass_=d.pass_,
                lba=d.lba,
                bytes_per_s=speed,
            )
    return None


def _out(db: Session, live: dict[str, Live], disc_id: str | None = None) -> list[DiscOut]:
    """All discs, last read first, or the one."""
    data = _data()
    running = select(Job.payload["disc_id"].as_string()).where(
        Job.kind == "disc_index", Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING))
    )
    # one statement, so one snapshot: two would show the counts of the index before as final
    stmt = select(Disc, Disc.id.in_(running))
    stmt = stmt.order_by(func.coalesce(Disc.last_read_at, Disc.created_at).desc())
    if disc_id is not None:
        stmt = stmt.where(Disc.id == disc_id)
    out = []
    for d, indexing in db.execute(stmt.execution_options(populate_existing=True)):
        try:
            s = disc_store.summary(data, d.id, d.sectors)
        except ValueError:  # one damaged file must not hide the others; this disc can be deleted
            log.warning("disc %s: damaged sector map", d.id)
            s = disc_store.Summary(0, 0, d.sectors, ["unread"] * disc_store.CELLS)
        progress = _progress(d, live) if d.want else None
        state: Literal["new", "reading", "waiting", "stopped", "done"]
        if d.want:
            state = "reading" if progress else "waiting"
        elif d.last_read_at is None:
            state = "new"
        else:
            state = "stopped" if s.left else "done"
        out.append(
            DiscOut(
                id=d.id,
                label=d.label,
                media=d.media,
                bytes=d.sectors * SECTOR,
                good_bytes=s.good * SECTOR,
                bad_bytes=s.bad * SECTOR,
                state=state,
                last_error=d.last_error,
                last_read_at=d.last_read_at,
                strip=s.strip,
                progress=progress,
                image_bytes=disc_store.image_bytes(data, d.id),
                skipped_tracks=sum(t["kind"] == "audio" for t in d.info["tracks"]),
                films=disc_store.films(d.info),
                counts=Counts(**(d.counts or {})),
                warnings=d.warnings or [],
                indexing=indexing,
            )
        )
    return out


@router.get("")
def list_discs(request: Request, db: Db) -> DiscsOut:
    live = request.app.state.agents
    discs = _out(db, live)
    return DiscsOut(
        agents=agents_out(db, live),
        discs=discs,
        free_bytes=disc_store.free(_data()),
        images_bytes=sum(d.image_bytes for d in discs),
    )


def _one(request: Request, db: Session, disc_id: str) -> DiscOut:
    if not (found := _out(db, request.app.state.agents, disc_id)):
        raise HTTPException(404, "disc_not_found")
    return found[0]


@router.get("/{disc_id}")
def get_disc(disc_id: str, request: Request, db: Db) -> DiscOut:
    return _one(request, db, disc_id)


class ReadIn(BaseModel):
    agent_id: str
    drive: str


def _read(disc_id: str, body: ReadIn, request: Request, db: Session, mode: str) -> DiscOut:
    with disc_store.lock(disc_id):
        disc = _get(db, disc_id)
        if disc.want:
            raise HTTPException(409, "disc_busy")
        _not_importing(db, disc_id)
        if disc.info["encrypted"]:
            raise HTTPException(409, "disc_encrypted")
        live: Live | None = request.app.state.agents.get(body.agent_id)
        here = live.drives if live and live.online and not live.outdated else []
        # without its description a film would be taken as data; the reader's next poll asks for it
        ready = any((d.id, d.disc_id) == (body.drive, disc_id) for d in here)
        if not ready or _description(disc_id, body.agent_id, body.drive) is None:
            raise HTTPException(409, "disc_not_in_drive")
        if not _begin(db, disc, mode, live, body.agent_id, body.drive):
            raise HTTPException(507, "disk_full")
        db.commit()
        return _one(request, db, disc_id)


@router.post("/{disc_id}/read")
def read(disc_id: str, body: ReadIn, request: Request, db: Db) -> DiscOut:
    """Read what is still missing; a stopped read goes on where it was."""
    return _read(disc_id, body, request, db, "read")


@router.post("/{disc_id}/retry")
def retry(disc_id: str, body: ReadIn, request: Request, db: Db) -> DiscOut:
    """Like `read`, and try the bad sectors again."""
    return _read(disc_id, body, request, db, "retry")


@router.post("/{disc_id}/stop")
def stop(disc_id: str, request: Request, db: Db) -> DiscOut:
    with disc_store.lock(disc_id):
        disc = _get(db, disc_id)
        if disc.want:
            # the reader learns of it when it polls: take what it read until then
            _late[disc_id] = (disc.want_agent or "", disc.run or "", monotonic() + LATE_SECONDS)
            end_read(db, disc)
            db.commit()
        return _one(request, db, disc_id)


@router.delete("/{disc_id}", status_code=204)
def delete(disc_id: str, db: Db) -> None:
    """The image, the map, the file list and the record. The record goes last, so an interrupted
    delete can be repeated."""
    with disc_store.lock(disc_id):
        disc = _get(db, disc_id)
        if disc.want:
            raise HTTPException(409, "disc_busy")
        _not_importing(db, disc_id)
        _late.pop(disc_id, None)
        disc_store.delete(_data(), disc_id)
        db.delete(disc)
        db.commit()
