"""Models settings: the built-ins, registered runners (ADR 0004), and the active embedder.
Switching the embedder queues a re-embed of every stored crop; names are never lost because
samples keep their crops and old vectors stay."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import faces, jobs, runners
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, now
from immascan_api.models import FaceEmbedding, FaceSample, Job, JobStatus, Model, Setting

router = APIRouter(prefix="/api", tags=["models"], dependencies=[Depends(require_session)])

BUILTINS = [
    ("yunet-2026may", "detect", "MIT"),
    (faces.SFACE_ID, "embed", "Apache-2.0"),
]


class ModelOut(BaseModel):
    id: str
    kind: str
    location: str
    url: str | None
    licence: str | None
    healthy: bool  # the runner answered `/info` just now
    ready: bool  # ...and has its weights (a runner waiting for the licence is healthy, not ready)
    state: str | None
    active: bool


class ModelsOut(BaseModel):
    models: list[ModelOut]
    embedder: str
    pending: int  # samples still without a vector from the active embedder
    reembedding: bool  # a re-embed job is queued or running


def _probe(db: Session, row: Model) -> ModelOut:
    """Ask the runner now and remember what it said (licence, threshold, healthy_at)."""
    out = ModelOut(
        id=row.id, kind=row.kind, location="runner", url=row.url, licence=row.licence,
        healthy=False, ready=False, state=None, active=faces.active_model(db) == row.id,
    )  # fmt: skip
    try:
        got = runners.info(row.url or "")
    except runners.RunnerError:
        return out
    if got["id"] != row.id:  # something else now answers on that URL
        return out
    row.healthy_at, row.licence = now(), got["licence"] or row.licence
    if got["threshold"] is not None:
        db.merge(Setting(key=f"threshold:{row.id}", value=float(got["threshold"])))
    out.healthy, out.ready, out.state, out.licence = True, got["ready"], got["state"], row.licence
    return out


def _present(model_id: str) -> bool:
    """A built-in is ready when its weights file is there (SFace is fetched at image build)."""
    return model_id != faces.SFACE_ID or faces.sface_path() is not None


def _pending(db: Session) -> int:
    """Samples the active embedder could still embed: no vector yet, and a crop on disk (one
    that was lost is skipped by the job, so it must not keep this above zero forever).
    shortcut: a stat per candidate, fine for thousands; upgrade if samples reach the 100k."""
    have = select(FaceEmbedding.sample_id).where(FaceEmbedding.model_id == faces.active_model(db))
    data = Settings.from_env().data
    todo = db.scalars(select(FaceSample.crop_path).where(FaceSample.id.not_in(have)))
    return sum((data / path).is_file() for path in todo)


def _reembedding(db: Session) -> bool:
    waiting = (JobStatus.QUEUED, JobStatus.RUNNING)
    return (
        db.scalar(select(Job.id).where(Job.kind == "re_embed", Job.status.in_(waiting)).limit(1))
        is not None
    )


@router.get("/models")
def list_models(db: Db) -> ModelsOut:
    active = faces.active_model(db)
    built = [
        ModelOut(
            id=i,
            kind=k,
            location="builtin",
            url=None,
            licence=lic,
            healthy=True,
            ready=_present(i),
            state="ready" if _present(i) else "missing",
            active=i == active,
        )
        for i, k, lic in BUILTINS
    ]
    runner_rows = db.scalars(select(Model).where(Model.location == "runner").order_by(Model.id))
    out = built + [_probe(db, r) for r in runner_rows]
    db.commit()
    return ModelsOut(
        models=out, embedder=active, pending=_pending(db), reembedding=_reembedding(db)
    )


class NewRunner(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: Annotated[str, StringConstraints(max_length=500)]


@router.post("/models", status_code=201)
def add_runner(body: NewRunner, db: Db) -> ModelOut:
    try:
        url = runners.normalize_url(body.url)
        got = runners.info(url)
    except runners.RunnerError as e:
        raise HTTPException(422 if str(e) == "invalid_runner_url" else 502, str(e)) from e
    if got["kind"] != "embed":  # the core only uses a runner as an embedder so far
        raise HTTPException(422, "unsupported_model_kind")
    if any(got["id"] == i for i, _, _ in BUILTINS):
        raise HTTPException(409, "model_exists")
    row = db.merge(
        Model(id=got["id"], kind="embed", location="runner", url=url, licence=got["licence"])
    )
    out = _probe(db, row)
    db.commit()
    return out


@router.delete("/models/{model_id}", status_code=204)
def remove_runner(model_id: str, db: Db) -> None:
    row = db.get(Model, model_id)
    if row is None or row.location != "runner":
        raise HTTPException(404, "model_not_found")
    if faces.active_model(db) == model_id:
        raise HTTPException(409, "model_active")
    db.delete(row)  # its stored vectors stay: registering the runner again makes them usable
    db.commit()


class EmbedderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: Annotated[str, StringConstraints(max_length=64)]


@router.put("/settings/embedder", status_code=202)
def set_embedder(body: EmbedderIn, db: Db) -> jobs.JobOut:
    """Make a model the active embedder and queue the re-embed of samples it has not seen."""
    if body.model_id == faces.SFACE_ID:
        if not _present(body.model_id):
            raise HTTPException(409, "model_not_ready")
    else:
        row = db.get(Model, body.model_id)
        if row is None or row.location != "runner" or row.kind != "embed":
            raise HTTPException(404, "model_not_found")
        if not _probe(db, row).ready:
            db.commit()
            raise HTTPException(409, "model_not_ready")
    db.merge(Setting(key="embedder", value=body.model_id))
    job = db.scalar(select(Job).where(Job.kind == "re_embed", Job.status == JobStatus.QUEUED))
    if job is None:
        job = Job(kind="re_embed", payload={})
        db.add(job)
    db.commit()
    return jobs.JobOut.model_validate(job)
