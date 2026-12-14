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

BUILTINS = faces.BUILTINS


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
    licence_text: str | None = None  # a runner's licence, word for word, while it answers
    licence_url: str | None = None
    licence_sha256: str | None = None  # sent back on accept: the text the user saw
    error: str | None = None  # the runner's code while `state` is error
    progress: float | None = None  # 0..1 while downloading
    packs: list[str] = []  # what this runner can switch to (Settings > Models)
    compose: bool = False  # the runner from the compose file (signed changes work there only)
    accepted: bool | None = None  # the runner has this licence text on record (None: not said)


class ModelsOut(BaseModel):
    models: list[ModelOut]
    embedder: str
    pending: int  # samples still without a vector from the active embedder
    reembedding: bool  # a re-embed job is queued or running
    default_runner: str | None = None  # why the compose runner that answered was not added


def _probe(db: Session, row: Model) -> ModelOut:
    """Ask the runner now and remember what it said (licence, threshold, healthy_at)."""
    out = ModelOut(
        id=row.id, kind=row.kind, location="runner", url=row.url, licence=row.licence,
        healthy=False, ready=False, state=None, active=faces.active_model(db) == row.id,
        compose=runners.is_compose(row.url),
    )  # fmt: skip
    try:  # the compose runner: read at the address that proved itself (once per request)
        got = runners.info(row.url or "", runners.check(row.url or "", db.info))
    except runners.RunnerError:
        return out
    if got["id"] != row.id:  # something else now answers on that URL
        return out
    row.healthy_at, row.licence = now(), got["licence"] or row.licence
    if got["threshold"] is not None:
        db.merge(Setting(key=f"threshold:{row.id}", value=float(got["threshold"])))
    out.healthy, out.ready, out.state, out.licence = True, got["ready"], got["state"], row.licence
    out.licence_text, out.licence_url = got["licence_text"], got["licence_url"]
    out.licence_sha256 = got["licence_sha256"]
    out.error, out.progress, out.packs = got["error"], got["progress"], got["packs"]
    out.accepted = got["accepted"]
    return out


def _register_default(db: Session) -> str | None:
    """Fill in the compose runner once it answers, so nobody types its address; returns the code
    of why one that answered was not added. It must prove it holds the token in its volume:
    when the runner is off, Docker asks the LAN's DNS, and another host by that name must never
    get face crops. It never replaces a model registered at another address. shortcut: one
    probe per listing while the runner is off; cache the miss if the page ever feels slow."""
    url = runners.default_url()
    if url is None:
        return None
    if (row := db.scalar(select(Model).where(Model.url == url))) is not None:
        # registered (perhaps by hand, before m19): say why no crop would go there
        try:  # read at the address that just proved itself; a changed pack is followed
            faces.follow_runner(db, row, runners.check(url, db.info))
        except runners.RunnerError as e:
            if str(e) in ("runner_key_missing", "runner_unverified", "runner_pack_taken"):
                return str(e)
            return None  # turned off: nothing to say
        return None
    try:
        runners.info(url)
    except runners.RunnerError:
        return None  # turned off: nothing to say
    try:
        dev = runners.check(url, db.info)
        got = runners.info(url, dev)  # what is registered comes from the proved address
    except runners.RunnerError as e:
        return "runner_key_missing" if str(e) == "runner_key_missing" else "runner_unverified"
    taken = db.get(Model, got["id"]) is not None or any(got["id"] == i for i, _, _ in BUILTINS)
    if got["kind"] == "embed" and not taken:
        db.add(Model(id=got["id"], kind="embed", location="runner", url=url,
                     licence=got["licence"]))  # fmt: skip
        db.flush()
    return None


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
    default_runner = _register_default(db)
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
        models=out, embedder=active, pending=_pending(db), reembedding=_reembedding(db),
        default_runner=default_runner,
    )  # fmt: skip


class NewRunner(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: Annotated[str, StringConstraints(max_length=500)]


@router.post("/models", status_code=201)
def add_runner(body: NewRunner, db: Db) -> ModelOut:
    try:
        url = runners.normalize_url(body.url)
    except runners.RunnerError as e:
        raise HTTPException(422, str(e)) from e
    if runners.is_compose(url):  # the compose runner typed in: its proof, as when filled in
        if code := _register_default(db):
            raise HTTPException(502, code)
        if (row := db.scalar(select(Model).where(Model.url == runners.default_url()))) is None:
            raise HTTPException(502, "runner_unreachable")
        out = _probe(db, row)
        db.commit()
        return out
    try:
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


class AcceptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    licence_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


@router.post("/models/{model_id}/accept")
def accept_licence(model_id: str, body: AcceptIn, db: Db) -> ModelOut:
    """ "Accept and download": the signed-in user accepted the licence text shown (its hash comes
    back); the runner records it in its volume and downloads. Only the compose runner's request
    is signed with the token from its volume; an address the user typed gets no signature."""
    row = _runner_row(db, model_id)
    try:
        dev = runners.check(row.url or "", db.info)
        runners.accept(row.url or "", row.id, body.licence_sha256, _token_for(row), dev)
    except runners.RunnerError as e:
        raise _refused(e) from e
    out = _probe(db, row)
    db.commit()
    return out


def _runner_row(db: Session, model_id: str) -> Model:
    row = db.get(Model, model_id)
    if row is None or row.location != "runner" or not row.url:
        raise HTTPException(404, "model_not_found")
    return row


def _token_for(row: Model) -> str | None:
    """The compose runner's key, for its address only: a typed address gets no signature."""
    return runners.compose_token() if runners.is_compose(row.url) else None


def _refused(e: runners.RunnerError) -> HTTPException:
    code = str(e)
    status = {"model_not_found": 404, "runner_busy": 409, "licence_changed": 409}.get(code, 502)
    return HTTPException(status, code)


class PackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: Annotated[str, StringConstraints(pattern=f"^{runners.RUNNER_ID.pattern}$")]


@router.put("/models/{model_id}/pack")
def switch_pack(model_id: str, body: PackIn, db: Db) -> ModelOut:
    """Settings > Models: the runner serves another of its packs (it downloads it; the licence
    is the same). If it was the active embedder, the new pack becomes active and every crop is
    re-embedded once it is ready; the old pack's vectors stay."""
    row = _runner_row(db, model_id)
    if body.model_id != row.id:
        try:
            dev = runners.check(row.url or "", db.info)  # the compose runner: pinned, proved
            runners.select(row.url or "", body.model_id, _token_for(row), dev)
            row = faces.follow_runner(db, row, dev)
        except runners.RunnerError as e:
            raise _refused(e) from e
    out = _probe(db, row)
    db.commit()
    return out


@router.delete("/models/{model_id}/weights")
def remove_weights(model_id: str, db: Db) -> ModelOut:
    """Settings > Models: the runner deletes its weights and its record of the licence
    acceptance; "Accept and download" brings them back."""
    row = _runner_row(db, model_id)
    if faces.active_model(db) == model_id:
        raise HTTPException(409, "model_active")
    try:
        dev = runners.check(row.url or "", db.info)
        runners.remove(row.url or "", row.id, _token_for(row), dev)
    except runners.RunnerError as e:
        raise _refused(e) from e
    out = _probe(db, row)
    db.commit()
    return out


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
    job = faces.queue_reembed(db)
    db.commit()
    return jobs.JobOut.model_validate(job)
