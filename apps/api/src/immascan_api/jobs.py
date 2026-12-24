import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Callable
from concurrent.futures import Executor, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import ColumnElement, Engine, case, false, or_, select, true, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import lowmem, zygote
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine, new_id, now
from immascan_api.models import Dispatcher, Job, JobStatus

log = logging.getLogger(__name__)
POLL_SECONDS = 0.2
TICK_SECONDS = 10.0  # beat, heartbeat file, dead-dispatcher check
# a beat unchanged this long (time.monotonic, as seen by the watcher) means its dispatcher is
# dead; above a tick plus the locked-DB retries, and above the containers' stop grace period
STALE_SECONDS = 60.0
RETRY_SECONDS = 30.0  # how long a beat or a result retries on "database is locked"
SLICE_SECONDS = 20.0  # a long job works this long, then raises `Again`
REPORT_SECONDS = 1.0  # throttle for live progress updates from handlers
API = "api"  # the API's dispatcher role; also re-queues jobs claimed before owners existed
PINNED = ("scan",)  # need the scanner (USB bus, drivers volume): always run in the API container
FIRST = ("scan_crop",)  # the user waits on the Split page for it
# run when nothing else waits, so the next page is cut first
LOW = ("photo_ocr", "photo_analyse", "video_scan")
# after those, in turns: videos take minutes each. A job of another kind comes to that by
# `remember(last=True)`
LAST = or_(Job.kind == "video_scan", Job.payload["last"].as_boolean())
HEARTBEAT = "worker.heartbeat"  # in the data dir; the worker container touches it while alive


class JobError(Exception):
    """Raised by handlers; the message is a snake_case code and becomes `jobs.error` as is."""


class JobLost(JobError):
    """The run no longer owns its job (its dispatcher was taken for dead): nothing is kept.
    Raise it as `JobLost("job_lost")`."""


class JobCancelled(JobError):
    """The job was cancelled (or lost ownership) while running: nothing is kept.
    Raise it as `JobCancelled("cancelled")`."""


class Again(Exception):
    """Raised by a long handler after its slice, to give the worker back: the job returns to the
    queue with its progress, behind the jobs that have not started yet."""


def noop(payload: dict[str, Any]) -> None:
    """Does nothing; exists so tests can drive the dispatcher."""


# Handlers run in worker processes, so they must be importable top-level functions. Feature
# modules add theirs here at import (main imports every router module).
NO_RETRY = ("scan_split", "scan_crop")
CANCELLABLE = {"tile_region", "geo_pack", "disc_hash"}
HANDLERS: dict[str, Callable[[dict[str, Any]], None]] = {"noop": noop}
# run in the transaction that marks a job of that kind failed (an error or a crashed worker)
ON_FAIL: dict[str, Callable[[Session, dict[str, Any]], None]] = {}
# run in the transaction in which the user retries a failed job of that kind
ON_RETRY: dict[str, Callable[[Session, dict[str, Any]], None]] = {}


def sweep_parts(data: Path, *subs: str) -> None:
    """Remove the `.part` files a crashed run left in these data folders; call before any job
    that writes there can run."""
    for sub in subs:
        for part in (data / sub).glob("*.part"):
            part.unlink(missing_ok=True)


def owns(s: Session, payload: dict[str, Any]) -> bool:
    """For a destructive handler, inside the transaction of its final commit: whether this run
    still owns its job. A no-op UPDATE, so it takes the write lock and no re-queue can slip in
    before the commit. True outside the dispatcher (a direct call)."""
    if (job := payload.get("_job")) is None:
        return True
    res = s.execute(
        update(Job)
        .where(Job.id == job[0], Job.owner == job[1], Job.status == JobStatus.RUNNING)
        .values(owner=Job.owner)
    )
    return bool(res.rowcount == 1)  # type: ignore[attr-defined]


def complete(s: Session, payload: dict[str, Any]) -> bool:
    """Like `owns`, and marks the job `done` in the same transaction so a late cancel after the
    handler's commit cannot flip a finished job to `cancelled`. True outside the dispatcher."""
    if (job := payload.get("_job")) is None:
        return True
    res = s.execute(
        update(Job)
        .where(Job.id == job[0], Job.owner == job[1], Job.status == JobStatus.RUNNING)
        .values(status=JobStatus.DONE, progress=1.0, finished_at=now())
    )
    return bool(res.rowcount == 1)  # type: ignore[attr-defined]


def remember(s: Session, payload: dict[str, Any], **values: Any) -> None:
    """Keep these with the payload, for the next slices of the job."""
    payload |= values
    if (job := payload.get("_job")) is not None:
        kept = {k: v for k, v in payload.items() if k != "_job"}
        s.execute(update(Job).where(Job.id == job[0], Job.owner == job[1]).values(payload=kept))


_reported: dict[tuple[str, str], float] = {}


def report(payload: dict[str, Any], fraction: float) -> bool:
    """Write `Job.progress` (throttled to ~once a second) while this run still owns the job.
    Returns False when the run no longer owns it; True for a direct call without `_job`."""
    if (job := payload.get("_job")) is None:
        return True
    key = (str(job[0]), str(job[1]))
    clock = time.monotonic()
    if (prev := _reported.get(key)) is not None and clock - prev < REPORT_SECONDS:
        return True
    if len(_reported) > 64:
        _reported.clear()
    _reported[key] = clock
    progress = max(0.0, min(1.0, float(fraction)))
    engine = make_engine(Settings.from_env().data / "immascan.db")
    try:
        with Session(engine) as s, s.begin():
            res = s.execute(
                update(Job)
                .where(Job.id == key[0], Job.owner == key[1], Job.status == JobStatus.RUNNING)
                .values(progress=progress)
            )
            ok = bool(res.rowcount == 1)  # type: ignore[attr-defined]
    except OperationalError:
        return True
    finally:
        engine.dispose()
    if not ok:
        _reported.pop(key, None)
    return ok


def _retry[T](fn: Callable[..., T], *args: Any) -> T:
    """Call `fn`, again with backoff for up to RETRY_SECONDS while SQLite says "database is
    locked" (another process's write outlasted busy_timeout)."""
    delay, end = 0.1, time.monotonic() + RETRY_SECONDS
    while True:
        try:
            return fn(*args)
        except OperationalError as e:
            if "locked" not in str(e) or time.monotonic() + delay > end:
                raise
        time.sleep(delay)
        delay = min(delay * 2, 5.0)


def _claim(
    engine: Engine, role: str, where: ColumnElement[bool]
) -> tuple[str, str, dict[str, Any], str] | None:
    """Move the oldest queued job that `where` admits to running, owned by a new claim of `role`:
    `FIRST` kinds before and `LOW` kinds after all others, `LAST` after those; else jobs that ran a
    slice (`Again`) after the fresh ones (NULL sorts first) and in turns, as each claim sets
    `started_at` anew. The SELECT comes first so an idle poll takes no write lock; the status guard
    on the UPDATE keeps the claim atomic when two dispatchers race for the same row."""
    # shortcut: started_at is wall clock, so after a step back one sliced job keeps the turn until
    # the clock catches up; order by a counter if that ever shows
    owner = f"{role}:{new_id()}"
    with Session(engine) as s, s.begin():
        job_id = s.scalar(
            select(Job.id)
            .where(Job.status == JobStatus.QUEUED, where)
            .order_by(
                Job.kind.not_in(FIRST),
                case((LAST, 2), (Job.kind.in_(LOW), 1), else_=0),
                Job.started_at,
                Job.id,
            )
            .limit(1)
        )
        if job_id is None:
            return None
        row = s.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == JobStatus.QUEUED)
            .values(status=JobStatus.RUNNING, started_at=now(), owner=owner)
            .returning(Job.id, Job.kind, Job.payload)
        ).first()
    return (row.id, row.kind, row.payload, owner) if row else None


def _finish(
    engine: Engine, job_id: str, owner: str, error: str | None, warn_lost: bool = True
) -> None:
    done = error is None
    with Session(engine) as s, s.begin():
        res = s.execute(
            update(Job)
            # only while it is still ours: a re-queued job belongs to another run now
            .where(Job.id == job_id, Job.status == JobStatus.RUNNING, Job.owner == owner)
            .values(
                status=JobStatus.DONE if done else JobStatus.FAILED,
                progress=1.0 if done else Job.progress,
                error=error,
                finished_at=now(),
            )
            .returning(Job.kind, Job.payload)
        )
        row = res.first()
        if row is not None and not done and (hook := ON_FAIL.get(row.kind)):
            hook(s, row.payload)
        if (
            row is None
            and done
            and s.scalar(
                select(Job.id).where(
                    Job.id == job_id, Job.status == JobStatus.DONE, Job.owner == owner
                )
            )
            is not None
        ):
            return
    if row is None and warn_lost:
        log.warning("job %s: taken for dead before it finished, result dropped", job_id)


def _again(engine: Engine, job_id: str, owner: str) -> None:
    """The run gave the worker back (`Again`): queued again, only while the job is still ours."""
    with Session(engine) as s, s.begin():
        s.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == JobStatus.RUNNING, Job.owner == owner)
            .values(status=JobStatus.QUEUED)
        )


def _of(role: str) -> ColumnElement[bool]:
    return Job.owner.startswith(f"{role}:", autoescape=True)


def _fresh() -> dict[str, Any]:
    """A job whose run was cut off starts over: it goes before the jobs that work in slices."""
    return {"status": JobStatus.QUEUED, "started_at": None, "progress": 0.0}


def requeue_own(engine: Engine, role: str) -> None:
    """At start: running jobs of an earlier life of this role go back to the queue (one
    dispatcher per role, so they are leftovers of a crash or a stop)."""
    legacy = Job.owner.is_(None) if role == API else false()
    with Session(engine) as s, s.begin():
        s.execute(
            update(Job)
            .where(Job.status == JobStatus.RUNNING, or_(_of(role), legacy))
            .values(**_fresh())
        )


def _tend(
    engine: Engine, role: str, seen: dict[str, tuple[int, float]], admit: ColumnElement[bool]
) -> None:
    """Bump this role's beat; re-queue the running jobs of a role whose beat this dispatcher has
    seen unchanged for STALE_SECONDS, but only kinds it runs itself (so scans only ever go back
    by the API's hand). `seen`: role -> (beat, time.monotonic() when first seen)."""
    with Session(engine) as s, s.begin():
        s.execute(
            insert(Dispatcher)
            .values(role=role, beat=1)
            .on_conflict_do_update(
                index_elements=[Dispatcher.role], set_={"beat": Dispatcher.beat + 1}
            )
        )
        clock = time.monotonic()
        for other, beat in s.execute(
            select(Dispatcher.role, Dispatcher.beat).where(Dispatcher.role != role)
        ):
            if other not in seen or seen[other][0] != beat:
                seen[other] = (beat, clock)
            elif clock - seen[other][1] >= STALE_SECONDS:
                s.execute(
                    update(Job)
                    .where(Job.status == JobStatus.RUNNING, _of(other), admit)
                    .values(**_fresh())
                )


def enqueue_once(db: Session, kind: str, photo_id: str) -> Job:
    """Queue a `kind` job for the photo unless one is already waiting (a job reads the photo
    only when it runs, so one waiting job covers every change made before it starts)."""
    job = db.scalar(
        select(Job).where(
            Job.kind == kind,
            Job.status == JobStatus.QUEUED,
            Job.payload["photo_id"].as_string() == photo_id,
        )
    )
    if job is None:
        job = Job(kind=kind, payload={"photo_id": photo_id})
        db.add(job)
        db.flush()  # the id (UUIDv7) fixes its place in the queue now
    return job


def _cancel_values() -> dict[str, Any]:
    return {"status": JobStatus.FAILED, "error": "cancelled", "owner": None, "finished_at": now()}


def cancel_queued(db: Session, photo_ids: list[str]) -> None:
    """Cancel every queued job belonging to these photos (does not commit)."""
    if not photo_ids:
        return
    db.execute(
        update(Job)
        .where(
            Job.status == JobStatus.QUEUED,
            Job.payload["photo_id"].as_string().in_(photo_ids),
        )
        .values(**_cancel_values())
    )


def worker_state() -> Literal["up", "down"] | None:
    """None when this process runs every job; otherwise `up` or `down` for the worker
    container, by the age of its heartbeat file."""
    settings = Settings.from_env()
    if settings.dispatch != "worker":
        return None
    try:
        age = time.time() - (settings.data / HEARTBEAT).stat().st_mtime
    except FileNotFoundError:
        return "down"
    return "up" if age < STALE_SECONDS else "down"


def new_pool(workers: int) -> Executor:
    """Low-memory mode's zygote while it lives (it hands each job the current environment
    itself), else a process pool."""
    if (z := zygote.running()) is not None:
        return z
    # workers come from a forkserver that keeps the environment of its first use; hand them the
    # current one so IMMASCAN_* settings (and per-test data dirs) reach the handlers
    return ProcessPoolExecutor(workers, initializer=_set_env, initargs=(dict(os.environ),))


def _set_env(env: dict[str, str]) -> None:
    os.environ.clear()  # also drop variables removed since the forkserver started
    os.environ.update(env)


def _lean(
    handler: Callable[[dict[str, Any]], None], payload: dict[str, Any], heavy: bool = False
) -> None:
    """Low-memory mode: what a job loaded (model sessions, heap) goes with it, also in a pool
    worker that lives on; a heavy one takes its turn with logins."""
    with lowmem.turn() if heavy else contextlib.nullcontext():
        try:
            handler(payload)
        finally:
            lowmem.release()


async def run_dispatcher(
    engine: Engine,
    workers: int,
    where: ColumnElement[bool] | None = None,
    heartbeat: Path | None = None,
    role: str = API,
    stop: Callable[[], bool] | None = None,
) -> None:
    """Run queued jobs that `where` admits (all by default), up to `workers` at once, as one
    dispatcher of `role`. Several dispatchers (one per role) may share a DB: claims are atomic,
    a dead one's jobs are re-queued by its beat. `heartbeat` is touched every tick. `stop`,
    checked every tick: once true, nothing more is claimed and this returns when the running
    jobs are done."""
    admit = true() if where is None else where
    await asyncio.to_thread(requeue_own, engine, role)
    pool = new_pool(workers)
    running: set[asyncio.Task[None]] = set()
    seen: dict[str, tuple[int, float]] = {}
    tick_at, draining = 0.0, False

    async def run(job_id: str, kind: str, payload: dict[str, Any], owner: str) -> None:
        nonlocal pool
        if isinstance(pool, zygote.Zygote):  # it may have died while idle: ask before the job, or
            pool = new_pool(workers)  # the job fails without having run
        used = pool
        error = None
        cancelled = again = False
        try:
            if (handler := HANDLERS.get(kind)) is None:
                error = "unknown_kind"
            else:
                # `_job` lets a destructive handler check it still owns the job (`owns`)
                args = (handler, {**payload, "_job": [job_id, owner]})
                await asyncio.get_running_loop().run_in_executor(
                    used, *((_lean, *args, kind in lowmem.HEAVY) if lowmem.active() else args)
                )
        except BrokenProcessPool:  # a worker died; the pool is unusable, so replace it
            # shortcut: every job in flight on that pool fails, with workers > 1 some of them
            # falsely; they stay retryable, upgrade if handlers run concurrently and crash.
            # (A zygote's child dying breaks nothing: new_pool gives the same zygote back.)
            error = "worker_crashed"
            if pool is used:
                pool = new_pool(workers)
            if pool is not used:
                used.shutdown(wait=False)
        except Again:
            again = True
        except Exception as e:
            cancelled = isinstance(e, JobCancelled)
            # no traceback, bounded size
            error = str(e) if isinstance(e, JobError) else f"{type(e).__name__}: {e}"[:500]
            if not isinstance(e, JobError):  # an unexpected failure: the kind and id only
                log.warning("job %s (%s) failed: %s", job_id, kind, type(e).__name__)
        try:
            if again:
                await asyncio.to_thread(_retry, _again, engine, job_id, owner)
                return
            await asyncio.to_thread(_retry, _finish, engine, job_id, owner, error, not cancelled)
        except Exception:  # row stays `running`; re-queued at this role's next start
            log.exception("job dispatcher: recording result of job %s failed", job_id)

    try:
        while True:
            if time.monotonic() >= tick_at:
                tick_at = time.monotonic() + TICK_SECONDS
                if heartbeat:  # first, so a slow DB does not make a live worker look dead
                    heartbeat.touch()
                try:
                    await asyncio.to_thread(_retry, _tend, engine, role, seen, admit)
                    if stop is not None and not draining and await asyncio.to_thread(stop):
                        log.warning("job dispatcher: stop requested, finishing running jobs")
                        draining = True
                except Exception:
                    log.exception("job dispatcher: beat failed")
            if draining:
                if not running:
                    return
            else:
                try:
                    while len(running) < workers and (
                        job := await asyncio.to_thread(_claim, engine, role, admit)
                    ):
                        task = asyncio.create_task(run(*job))
                        running.add(task)
                        task.add_done_callback(running.discard)
                except Exception:
                    log.exception("job dispatcher: claim failed")
            if running:
                await asyncio.wait(set(running), timeout=POLL_SECONDS)
            else:
                await asyncio.sleep(POLL_SECONDS)
    finally:
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        # shortcut: a job still running at shutdown stays `running` until this role starts
        # again (or the other dispatcher sees its beat stop), but its worker process is not
        # killed so it delays exit; upgrade when a handler can outlast the stop grace period.
        pool.shutdown(wait=False, cancel_futures=True)


router = APIRouter(prefix="/api/jobs", tags=["jobs"], dependencies=[Depends(require_session)])


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    kind: str
    payload: dict[str, Any]
    status: JobStatus
    progress: float
    error: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None


class JobPage(BaseModel):
    items: list[JobOut]
    next_cursor: str | None
    worker: Literal["up", "down"] | None  # the worker container, None when the API runs all jobs


@router.get("")
def list_jobs(
    db: Db,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: str | None = None,
    kind: str | None = None,
    status: JobStatus | None = None,
) -> JobPage:
    """Newest first (UUIDv7 ids sort by creation time); `cursor` is the last id seen. A cancelled
    job is `failed` with error `cancelled`."""
    stmt = select(Job).order_by(Job.id.desc()).limit(limit + 1)
    if kind:
        stmt = stmt.where(Job.kind == kind)
    if status:
        stmt = stmt.where(Job.status == status)
    if cursor:
        stmt = stmt.where(Job.id < cursor)
    rows = list(db.scalars(stmt))
    page = rows[:limit]
    return JobPage(
        items=[JobOut.model_validate(j) for j in page],
        next_cursor=page[-1].id if len(rows) > limit else None,
        worker=worker_state(),
    )


def _get(db: Session, job_id: str) -> Job:
    if (job := db.get(Job, job_id)) is None:
        raise HTTPException(404, "job_not_found")
    return job


@router.get("/{job_id}")
def get_job(job_id: str, db: Db) -> JobOut:
    return JobOut.model_validate(_get(db, job_id))


@router.post("/{job_id}/retry", status_code=202)
def retry_job(job_id: str, db: Db) -> JobOut:
    # a split or crop is redone from the Split screen: replaying an old one would re-cut the
    # scan from stale boxes and drop the photos (and their metadata) made since
    if (old := db.get(Job, job_id)) is not None and old.kind in NO_RETRY:
        raise HTTPException(409, "job_not_retryable")
    job = db.scalars(
        update(Job)
        .where(
            Job.id == job_id,
            Job.status == JobStatus.FAILED,
            or_(Job.error.is_(None), Job.error != "cancelled"),
        )
        .values(
            status=JobStatus.QUEUED, progress=0.0, error=None, started_at=None, finished_at=None
        )
        .returning(Job)
    ).one_or_none()
    if job is None:
        if _get(db, job_id).error == "cancelled":  # 404 when missing
            raise HTTPException(409, "job_cancelled")
        raise HTTPException(409, "job_not_failed")
    if hook := ON_RETRY.get(job.kind):
        hook(db, job.payload)
    db.commit()
    return JobOut.model_validate(job)


@router.post("/{job_id}/cancel")
def cancel_job(job_id: str, db: Db) -> JobOut:
    if (old := db.get(Job, job_id)) is not None and old.kind not in CANCELLABLE:
        raise HTTPException(409, "job_not_cancellable")
    job = db.scalars(
        update(Job)
        .where(
            Job.id == job_id,
            Job.kind.in_(CANCELLABLE),
            Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
        )
        .values(**_cancel_values())
        .returning(Job)
    ).one_or_none()
    if job is None:
        _get(db, job_id)  # 404 when missing
        raise HTTPException(409, "job_already_finished")
    db.commit()
    return JobOut.model_validate(job)
