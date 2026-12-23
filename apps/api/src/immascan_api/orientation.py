"""Which orientation model turns photos without clear faces (m31). Both ship in the image; a
benchmark job times them on the photos in `orientation_bench/` where jobs run (same worker pool,
same threads) and picks v2 when it averages under LIMIT_MS per photo, else v1. The user may choose
a model in Settings, which sticks; IMMASCAN_ORIENTATION, when set, wins over both. Only new cuts
are oriented, so a change never turns photos already cut."""

import statistics
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, Literal

import cv2
import numpy as np
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import imaging, jobs, lowmem
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine, now
from immascan_api.models import Job, JobStatus, Setting

BENCH = Path(__file__).parent / "orientation_bench"
LIMIT_MS = 1000.0  # the user's rule (2026-12-17): v2 only when it averages under a second a photo
KIND = "orientation_benchmark"
QUEUED = "orientation_benchmark_queued"  # the app version that queued the first benchmark
ENV = "orientation_env"  # the worker container's IMMASCAN_ORIENTATION (it cuts, not the API)
RUNS = 3  # timing passes; the median's: host load can double one pass
# one pass decides when its mean is this far off LIMIT_MS (load only slows a pass, so a fast one is
# conclusive; 0.7 leaves room for timer jitter); a slow host (a Pi: seconds) runs it once, not
# three times; 1.4: a 40 % load spike over a whole pass at first start, with nothing else queued,
# is unlikely; between them the median of RUNS passes decides
CLEAR = (0.7 * LIMIT_MS, 1.4 * LIMIT_MS)
# a mean this far over LIMIT_MS after two photos is conclusive: stop, so a slow Pi (3-30 s a photo)
# does not hold the only worker for minutes
GIVE_UP = 2 * LIMIT_MS
Model = Literal["v1", "v2"]
Choice = Literal["auto", "v1", "v2"]


class Run(BaseModel):
    ms: float  # mean per photo, model load excluded
    correct: int  # photos whose turn it found
    photos: int | None = None  # photos timed when stopped early; None: all of Benchmark.total


class Benchmark(BaseModel):
    v1: Run | None  # None: the model's files are missing or off their pin
    v2: Run | None
    total: int
    measured_at: str
    pick: Model


def _benchmark(db: Session) -> Benchmark | None:
    """None when there is none, or a stored one does not parse (Settings and cuts then use v1)."""
    row = db.get(Setting, KIND)
    try:
        return None if row is None else Benchmark.model_validate(row.value)
    except ValidationError:
        return None


def _choice(db: Session) -> Choice:
    row = db.get(Setting, "orientation_choice")
    return row.value if row is not None and row.value in ("v1", "v2") else "auto"


def decide(db: Session, env: str | None) -> tuple[Model, str]:
    """The model the next cut uses and what decided it (as Settings says): `env`
    (IMMASCAN_ORIENTATION of the process that cuts), else the user's choice, else the benchmark's
    pick, else v1 (default); v2 only while its files are there and pinned (else missing)."""
    model, by = (env, "env") if env else (_choice(db), "choice")
    if model == "auto":
        # shortcut: a stored pick still applies in low-memory mode (a benchmark run there by
        # hand, or a data dir moved from a bigger host); upgrade if moved v2 picks OOM a Zero
        bench = _benchmark(db)
        model, by = (bench.pick, "benchmark") if bench else ("v1", "default")
    if model == "v2" and not imaging.v2_ready():
        return "v1", "missing"
    return model, by  # type: ignore[return-value]


def _env(db: Session) -> str | None:
    """IMMASCAN_ORIENTATION where cuts run: with a worker container, the one it stored at start."""
    if Settings.from_env().dispatch == "worker" and (row := db.get(Setting, ENV)) is not None:
        return row.value if row.value in ("v1", "v2") else None
    return Settings.from_env().orientation


def note_env(engine: Engine) -> None:
    """The worker container, at start: its IMMASCAN_ORIENTATION, for Settings."""
    with Session(engine) as s, s.begin():
        s.merge(Setting(key=ENV, value=Settings.from_env().orientation))


def measure(model: Model, progress: Callable[[float], object] | None = None) -> Run | None:
    """Time the classifier alone on each benchmark photo, photo i turned i % 4 quarter turns (as
    `imaging.orient` calls it: BGR, 640 px); one pass's mean per photo when it is outside CLEAR,
    else the median of RUNS passes' means (v1's time never decides, so one pass). A mean over
    GIVE_UP from the second photo on ends the pass at once.
    One untimed call first: loading the model and checking its pin happen once per worker
    process, not per photo. None without v1's files; `imaging.orientation_probs` answers "v2"
    with v1 when v2's files are missing, so only measure v2 when `imaging.v2_ready()`."""
    photos = [np.asarray(cv2.imread(str(p)), np.uint8) for p in sorted(BENCH.glob("*.jpg"))]
    classify = partial(imaging.orientation_probs, model=model)
    if classify(photos[0]) is None:
        return None
    runs = RUNS if model == "v2" else 1
    means, correct, done = [], 0, 0
    for run in range(runs):
        took = 0.0
        for i, photo in enumerate(photos):
            bgr = np.ascontiguousarray(np.rot90(photo, i % 4))
            start = time.perf_counter()
            probs = classify(bgr)
            took += time.perf_counter() - start
            if run == 0:
                correct += probs is not None and int(probs.argmax()) == i % 4
            done += 1
            if run == 0 and i >= 1 and 1000 * took / (i + 1) > GIVE_UP:
                if progress:
                    progress(1.0)
                return Run(ms=round(1000 * took / (i + 1), 1), correct=correct, photos=i + 1)
            if progress:
                progress(done / (runs * len(photos)))
        means.append(took / len(photos))
        if run == 0 and not CLEAR[0] <= 1000 * means[0] <= CLEAR[1]:
            break
    return Run(ms=round(1000 * statistics.median(means), 1), correct=correct)


def orientation_benchmark(payload: dict[str, Any]) -> None:
    """Job: measure both models and store the result and its pick (the user's choice stays)."""
    ready = imaging.v2_ready()
    v1 = measure("v1", lambda f: jobs.report(payload, f / 2))
    v2 = measure("v2", lambda f: jobs.report(payload, 0.5 + f / 2)) if ready else None
    pick: Model = "v2" if v2 is not None and v2.ms < LIMIT_MS else "v1"
    result = Benchmark(
        v1=v1, v2=v2, total=len(list(BENCH.glob("*.jpg"))), measured_at=now(), pick=pick
    )
    engine = make_engine(Settings.from_env().data / "immascan.db")
    try:
        with Session(engine) as s:
            s.merge(Setting(key=KIND, value=result.model_dump()))
            s.commit()
    finally:
        engine.dispose()


jobs.HANDLERS[KIND] = orientation_benchmark


def _waiting(db: Session) -> Job | None:
    return db.scalar(
        select(Job).where(Job.kind == KIND, Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)))
    )


def _failed(db: Session) -> bool:
    """The newest benchmark job failed (Settings says so; Run again is the retry)."""
    last = db.scalar(select(Job.status).where(Job.kind == KIND).order_by(Job.id.desc()).limit(1))
    return last == JobStatus.FAILED


def queue_first_benchmark(engine: Engine) -> None:
    """At start, until a result is stored: one benchmark job per app version (a failing one is not
    queued again at every start), when v2 is there to choose (without it the model is v1 anyway;
    checked again at the next start). Not in low-memory mode: the model is v1 there (v2's run
    alone needs ~140 MB more) unless the user runs the benchmark or picks v2 in Settings.
    shortcut: the API's memory decides, also when a worker container (which may have more or
    less) runs the jobs; upgrade if a worker should report its own mode."""
    if lowmem.active():
        return
    version = Settings.from_env().version
    with Session(engine) as s, s.begin():
        tried = s.get(Setting, QUEUED)
        if (
            _benchmark(s) is None
            and _waiting(s) is None
            and (tried is None or tried.value != version)
            and imaging.v2_ready()
        ):
            s.add(Job(kind=KIND, payload={}))
            s.merge(Setting(key=QUEUED, value=version))


router = APIRouter(
    prefix="/api/settings/orientation",
    tags=["orientation"],
    dependencies=[Depends(require_session)],
)


class ChoiceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    choice: Choice


class OrientationOut(BaseModel):
    choice: Choice  # auto: the benchmark's pick
    active: Model  # what new cuts use now
    env: Model | None  # IMMASCAN_ORIENTATION where cuts run, which wins over the choice
    v2_ready: bool
    benchmark: Benchmark | None
    job_id: str | None  # a benchmark waiting or running
    failed: bool  # the last benchmark failed


def _out(db: Session) -> OrientationOut:
    job, env = _waiting(db), _env(db)
    return OrientationOut(
        choice=_choice(db),
        active=decide(db, env)[0],
        env=env,  # type: ignore[arg-type]
        v2_ready=imaging.v2_ready(),
        benchmark=_benchmark(db),
        job_id=job.id if job else None,
        failed=job is None and _failed(db),
    )


@router.get("")
def get_orientation(db: Db) -> OrientationOut:
    return _out(db)


@router.put("")
def put_orientation(body: ChoiceIn, db: Db) -> OrientationOut:
    """The user's model for new cuts; `auto` follows the benchmark again."""
    if body.choice == "v2" and not imaging.v2_ready():
        raise HTTPException(409, "model_not_ready")
    db.merge(Setting(key="orientation_choice", value=body.choice))
    db.commit()
    return _out(db)


@router.post("/benchmark", status_code=202)
def run_benchmark(db: Db) -> jobs.JobOut:
    """Measure both models again; the result's pick applies only while the choice is `auto`."""
    if (job := _waiting(db)) is None:
        db.add(job := Job(kind=KIND, payload={}))
        db.commit()
    return jobs.JobOut.model_validate(job)
