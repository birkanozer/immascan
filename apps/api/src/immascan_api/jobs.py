import asyncio
import logging
import os
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api.auth import require_session
from immascan_api.db import Db, now
from immascan_api.models import Job, JobStatus

log = logging.getLogger(__name__)
POLL_SECONDS = 0.2


class JobError(Exception):
    """Raised by handlers; the message is a snake_case code and becomes `jobs.error` as is."""


def noop(payload: dict[str, Any]) -> None:
    """Does nothing; exists so tests can drive the dispatcher."""


# Handlers run in worker processes, so they must be importable top-level functions. Feature
# modules add theirs here at import (main imports every router module).
NO_RETRY = ("scan_split", "scan_crop")
HANDLERS: dict[str, Callable[[dict[str, Any]], None]] = {"noop": noop}


def _claim(engine: Engine) -> tuple[str, str, dict[str, Any]] | None:
    """Move the oldest queued job to running. The SELECT comes first so an idle poll takes no
    write lock; the status guard on the UPDATE keeps the claim atomic."""
    with Session(engine) as s, s.begin():
        job_id = s.scalar(
            select(Job.id).where(Job.status == JobStatus.QUEUED).order_by(Job.id).limit(1)
        )
        if job_id is None:
            return None
        row = s.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == JobStatus.QUEUED)
            .values(status=JobStatus.RUNNING, started_at=now())
            .returning(Job.id, Job.kind, Job.payload)
        ).first()
    return (row.id, row.kind, row.payload) if row else None


def _finish(engine: Engine, job_id: str, error: str | None) -> None:
    done = error is None
    with Session(engine) as s, s.begin():
        s.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == JobStatus.RUNNING)
            .values(
                status=JobStatus.DONE if done else JobStatus.FAILED,
                # shortcut: progress jumps 0 -> 1 on completion, upgrade when a handler needs
                # live progress (child process would write it to the DB or a queue).
                progress=1.0 if done else Job.progress,
                error=error,
                finished_at=now(),
            )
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


def requeue_running(engine: Engine) -> None:
    # shortcut: assumes one API process (every `running` row is a leftover of a crash), upgrade
    # to a heartbeat/lease per job if uvicorn ever runs with more than one worker process.
    with Session(engine) as s, s.begin():
        s.execute(
            update(Job).where(Job.status == JobStatus.RUNNING).values(status=JobStatus.QUEUED)
        )


def new_pool(workers: int) -> ProcessPoolExecutor:
    # workers come from a forkserver that keeps the environment of its first use; hand them the
    # current one so IMMASCAN_* settings (and per-test data dirs) reach the handlers
    return ProcessPoolExecutor(workers, initializer=_set_env, initargs=(dict(os.environ),))


def _set_env(env: dict[str, str]) -> None:
    os.environ.clear()  # also drop variables removed since the forkserver started
    os.environ.update(env)


async def run_dispatcher(engine: Engine, workers: int) -> None:
    await asyncio.to_thread(requeue_running, engine)  # crash recovery
    pool = new_pool(workers)
    running: set[asyncio.Task[None]] = set()

    async def run(job_id: str, kind: str, payload: dict[str, Any]) -> None:
        nonlocal pool
        used = pool
        error = None
        try:
            if (handler := HANDLERS.get(kind)) is None:
                error = "unknown_kind"
            else:
                await asyncio.get_running_loop().run_in_executor(used, handler, payload)
        except BrokenProcessPool:  # a worker died; the pool is unusable, so replace it
            # shortcut: every job in flight on that pool fails, with workers > 1 some of them
            # falsely; they stay retryable, upgrade if handlers run concurrently and crash.
            error = "worker_crashed"
            if pool is used:
                pool = new_pool(workers)
            used.shutdown(wait=False)
        except Exception as e:
            # no traceback, bounded size
            error = str(e) if isinstance(e, JobError) else f"{type(e).__name__}: {e}"[:500]
            if not isinstance(e, JobError):  # an unexpected failure: the kind and id only
                log.warning("job %s (%s) failed: %s", job_id, kind, type(e).__name__)
        try:
            await asyncio.to_thread(_finish, engine, job_id, error)
        except Exception:  # row stays `running` and is re-queued on the next start
            log.exception("job dispatcher: recording result of job %s failed", job_id)

    try:
        while True:
            try:
                while len(running) < workers and (job := await asyncio.to_thread(_claim, engine)):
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
        # shortcut: a job still running at shutdown stays `running` and is re-queued on the next
        # start, but its worker process is not killed so it delays exit; upgrade when a handler
        # can outlast the container stop grace period (kill workers, checkpoint the handler).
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


@router.get("")
def list_jobs(
    db: Db, limit: Annotated[int, Query(ge=1, le=200)] = 50, cursor: str | None = None
) -> JobPage:
    """Newest first (UUIDv7 ids sort by creation time); `cursor` is the last id seen."""
    stmt = select(Job).order_by(Job.id.desc()).limit(limit + 1)
    if cursor:
        stmt = stmt.where(Job.id < cursor)
    rows = list(db.scalars(stmt))
    page = rows[:limit]
    return JobPage(
        items=[JobOut.model_validate(j) for j in page],
        next_cursor=page[-1].id if len(rows) > limit else None,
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
        .where(Job.id == job_id, Job.status == JobStatus.FAILED)
        .values(
            status=JobStatus.QUEUED, progress=0.0, error=None, started_at=None, finished_at=None
        )
        .returning(Job)
    ).one_or_none()
    if job is None:
        _get(db, job_id)  # 404 when missing
        raise HTTPException(409, "job_not_failed")
    db.commit()
    return JobOut.model_validate(job)
