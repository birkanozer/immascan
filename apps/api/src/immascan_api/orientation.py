"""Which orientation model turns photos without clear faces (m31). Both ship in the image; a
benchmark job times them on the photos in `orientation_bench/` where jobs run (same worker pool,
same threads) and picks v2 when it averages under LIMIT_MS per photo, else v1. The user may choose
a model in Settings, which sticks; IMMASCAN_ORIENTATION, when set, wins over both. Only new cuts
are oriented, so a change never turns photos already cut."""

import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, Literal

import cv2
import numpy as np
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import imaging, jobs
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine, now
from immascan_api.models import Job, JobStatus, Setting

BENCH = Path(__file__).parent / "orientation_bench"
LIMIT_MS = 1000.0  # the user's rule (2026-12-17): v2 only when it averages under a second a photo
KIND = "orientation_benchmark"
Model = Literal["v1", "v2"]
Choice = Literal["auto", "v1", "v2"]


class Run(BaseModel):
    ms: float  # mean per photo, model load excluded
    correct: int  # photos whose turn it found


class Benchmark(BaseModel):
    v1: Run | None  # None: the model's files are missing or off their pin
    v2: Run | None
    total: int
    measured_at: str
    pick: Model


def _benchmark(db: Session) -> Benchmark | None:
    row = db.get(Setting, KIND)
    return None if row is None else Benchmark.model_validate(row.value)


def _choice(db: Session) -> Choice:
    row = db.get(Setting, "orientation_choice")
    return "auto" if row is None else row.value


def active(db: Session) -> Model:
    """The model the next cut uses: IMMASCAN_ORIENTATION, else the user's choice, else the
    benchmark's pick, else v1; v2 only while its files are there and pinned."""
    model = Settings.from_env().orientation or _choice(db)
    if model == "auto":
        model = bench.pick if (bench := _benchmark(db)) else "v1"
    return "v2" if model == "v2" and imaging.v2_ready() else "v1"


def measure(model: Model, progress: Callable[[float], object] | None = None) -> Run | None:
    """Time the classifier alone on each benchmark photo, photo i turned i % 4 quarter turns (as
    `imaging.orient` calls it: BGR, 640 px). One untimed call first: loading the model and
    checking its pin happen once per worker process, not per photo. None without the model."""
    photos = [np.asarray(cv2.imread(str(p)), np.uint8) for p in sorted(BENCH.glob("*.jpg"))]
    classify = partial(imaging.orientation_probs, model=model)
    if classify(photos[0]) is None:
        return None
    took, correct = 0.0, 0
    for i, photo in enumerate(photos):
        bgr = np.ascontiguousarray(np.rot90(photo, i % 4))
        start = time.perf_counter()
        probs = classify(bgr)
        took += time.perf_counter() - start
        correct += probs is not None and int(probs.argmax()) == i % 4
        if progress:
            progress((i + 1) / len(photos))
    return Run(ms=round(1000 * took / len(photos), 1), correct=correct)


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


def queue_first_benchmark(engine: Engine) -> None:
    """At start, until a result is stored: one benchmark job, when v2 is there to choose (without
    it the model is v1 anyway; checked again at the next start)."""
    with Session(engine) as s, s.begin():
        if s.get(Setting, KIND) is None and _waiting(s) is None and imaging.v2_ready():
            s.add(Job(kind=KIND, payload={}))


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
    env: Model | None  # IMMASCAN_ORIENTATION, which wins over the choice
    v2_ready: bool
    benchmark: Benchmark | None
    job_id: str | None  # a benchmark waiting or running


def _out(db: Session) -> OrientationOut:
    job = _waiting(db)
    return OrientationOut(
        choice=_choice(db),
        active=active(db),
        env=Settings.from_env().orientation,  # type: ignore[arg-type]
        v2_ready=imaging.v2_ready(),
        benchmark=_benchmark(db),
        job_id=job.id if job else None,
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
