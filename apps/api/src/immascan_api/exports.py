"""Export targets, export jobs and the worker that sends photos to them."""

import contextlib
import json
import logging
import os
import re
import shutil
import string
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import numpy as np
import pyvips
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from immascan_api import (
    auth,
    embeddings,
    imaging,
    jobs,
    lowmem,
    metadata,
    ocr_debug,
    orientation_debug,
    restore,
    transports,
    vault,
)
from immascan_api.cleanup import after_export, setting
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine, now
from immascan_api.models import (
    Export,
    ExportHash,
    ExportTarget,
    FaceSample,
    Job,
    Person,
    Photo,
    PhotoFace,
)
from immascan_api.transports import (
    FolderTransport,
    FtpTransport,
    ImmichTransport,
    SftpTransport,
    SmbTransport,
    Transport,
    TransportError,
    safe_dir,
)

log = logging.getLogger(__name__)
DEFAULT_TEMPLATE = "{date}_{place}_{seq}"
DEFAULT_QUALITY = 90


class Cfg(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FolderCfg(Cfg):
    path: str = ""  # below the configured export root


class FtpCfg(Cfg):
    host: str = Field(min_length=1)
    port: int = Field(21, ge=1, le=65535)
    username: str = ""
    path: str = ""
    tls: bool = False
    tls_verify: bool = True


class SftpCfg(Cfg):
    host: str = Field(min_length=1)
    port: int = Field(22, ge=1, le=65535)
    username: str = Field(min_length=1)
    path: str = ""
    host_key: str | None = None  # SHA256 fingerprint, pinned on first connect


class SmbCfg(Cfg):
    host: str = Field(min_length=1)
    share: str = Field(min_length=1, pattern=r"^[^\\/]+$")
    username: str = Field(min_length=1)
    path: str = ""

    @field_validator("path")
    @classmethod
    def no_dotdot(cls, v: str) -> str:
        if ".." in re.split(r"[\\/]", v):
            raise ValueError("path_outside_share")
        return v


class ImmichCfg(Cfg):
    url: str = Field(pattern=r"^https?://")
    tls_verify: bool = True  # self-signed certs are normal on a LAN


CONFIGS: dict[str, type[Cfg]] = {
    "folder": FolderCfg,
    "ftp": FtpCfg,
    "sftp": SftpCfg,
    "smb": SmbCfg,
    "immich": ImmichCfg,
}


ENDPOINT = ("host", "port", "username", "share", "url", "tls", "tls_verify", "host_key")


def check_config(kind: str, config: dict[str, Any]) -> dict[str, Any]:
    """Validated config of `kind`; a folder path must stay under the export root."""
    if (model := CONFIGS.get(kind)) is None:
        raise HTTPException(422, "unsupported_kind")
    try:
        cfg = model.model_validate(config).model_dump()
    except ValidationError:
        raise HTTPException(422, "invalid_config") from None
    if kind == "folder":
        try:
            safe_dir(Settings.from_env().export_root, cfg["path"])
        except TransportError:
            raise HTTPException(422, "path_outside_root") from None
    else:  # an unresolvable host passes (the network may be down now); every connect checks again
        try:
            host = (urlsplit(cfg["url"]).hostname or "") if kind == "immich" else cfg["host"]
            transports.vet(host)
        except ValueError:  # a URL urlsplit cannot parse
            raise HTTPException(422, "invalid_config") from None
        except TransportError as e:
            if str(e) == "invalid_config":
                raise HTTPException(422, "invalid_config") from None
    return cfg


def open_transport(target: ExportTarget, secret_key: bytes, db: Session) -> Transport:
    """Connect to `target`. The SFTP host key is pinned on the target at first connect."""
    cfg = target.config
    try:
        password = vault.unseal(secret_key, target.secret) if target.secret else None
        key = vault.unseal(secret_key, target.private_key) if target.private_key else None
    except InvalidToken:  # secret.key was replaced or lost: the password must be entered again
        raise TransportError("secret_unreadable") from None
    match target.kind:
        case "folder":
            return FolderTransport(Settings.from_env().export_root, cfg["path"])
        case "ftp":
            return FtpTransport(cfg, password)
        case "smb":
            return SmbTransport(cfg, password)
        case "immich":
            return ImmichTransport(cfg, password)
        case "sftp":

            def pin(fp: str) -> None:
                target.config = cfg | {"host_key": fp}  # new dict: JSON columns are not mutable
                db.commit()

            return SftpTransport(cfg, password, pin, key)
    raise TransportError("unsupported_kind")


# --- files ---------------------------------------------------------------------------------


def slug(text: str) -> str:
    return re.sub(r"[^\w.-]+", "_", text).strip("._") or "x"


def photo_date(p: Photo) -> str:
    if p.date_kind == "none" or not p.date_from:
        return "undated"
    return p.date_from[: {"exact": 10, "month": 7}.get(p.date_kind, 4)]


def created_at(p: Photo) -> str | None:
    """The photo's date as UTC ISO for targets that store one (Immich); None when undated.
    A year or month date is the first day of it."""
    if p.date_kind == "none" or not p.date_from:
        return None
    y, m, d = [*p.date_from.split("-"), "01", "01"][:3]
    return f"{y}-{m}-{d[:2]}T00:00:00+00:00"


def filename(template: str, p: Photo) -> str:
    """Name without extension from `{date}`, `{place}`, `{seq}` (photo number within its scan);
    a bad template falls back to the default. Everything is reduced to safe characters."""
    values = {
        "date": photo_date(p),
        "place": slug(p.place_name or "unknown"),
        "seq": f"{p.index + 1:03d}",
    }
    fmt = string.Formatter()
    try:
        # only plain {date} {place} {seq}: no attribute access, indexing, conversion or format
        # spec (`{date:>999999999}` would build a huge string)
        fields = [f for f in fmt.parse(template) if f[1] is not None]
        plain = all(f[1] in values and not f[2] and not f[3] for f in fields)
    except ValueError:  # unbalanced braces
        plain = False
    name = fmt.vformat(template if plain else DEFAULT_TEMPLATE, (), values)
    return slug(name)[:120]


def named_faces(db: Session, photo_id: str) -> list[metadata.Face]:
    """The photo's faces that have a name, for the writer (regions, PersonInImage, keywords).
    An automatic tag counts (the user saw it in Review before marking the photo ready)."""
    rows = db.execute(
        select(PhotoFace.box, Person.name)
        .join(FaceSample, FaceSample.id == PhotoFace.sample_id)
        .join(Person, Person.id == func.coalesce(FaceSample.person_id, PhotoFace.auto_person_id))
        .where(PhotoFace.photo_id == photo_id)
        .order_by(PhotoFace.id)
    )
    return [metadata.Face(name, (b["x"], b["y"], b["w"], b["h"])) for b, name in rows]


def export_file(
    data: Path,
    photo: Photo,
    quality: int | None,
    db_quality: int,
    tmp: Path,
    faces: Sequence[metadata.Face] = (),
    fmt: str = "jpeg",
) -> Path:
    """The file to upload, with the photo's date, place, description and keywords written in.
    JPEG: a render.jpg is copied unless a quality is asked for; otherwise `imaging.render`
    (master + rotation) is encoded. TIFF (lossless): always built from the master and the
    settings (`restore.process`, 8-bit sRGB), never from the stored JPEG render. `faces` are the
    named faces (normalised boxes on this oriented image)."""
    ext = ".tif" if fmt == "tiff" else ".jpg"
    plain = tmp / f"plain{ext}"
    if fmt == "tiff":
        restore.process(data, photo).tiffsave(
            str(plain), compression="deflate", predictor="horizontal"
        )
    elif photo.render_path and quality is None:  # a render is already a rotated JPEG
        shutil.copyfile(data / photo.render_path, plain)
    else:  # carries the rotation; a master is never rotated itself
        imaging.render(data, photo).write_to_file(str(plain), Q=quality or db_quality)
    out = tmp / f"export{ext}"
    metadata.write(plain, out, photo, faces, version=Settings.from_env().version)
    plain.unlink()  # /tmp is RAM in the compose example: one full-size copy at a time
    return out


def unique(t: Transport, base: str, ext: str, photo_id: str) -> str:
    """`base.ext`, or `base-<photo id tail>.ext` when the target already has a file of that name.
    The second form is this photo's own name: sending again overwrites it."""
    name = f"{base}{ext}"
    return name if not t.exists(name) else f"{base}-{photo_id[-6:]}{ext}"


# --- targets declared in the environment ----------------------------------------------------

TARGET_ENV = "IMMASCAN_TARGET_"


def _declared(ident: str, env: Mapping[str, str]) -> TargetIn:
    """IMMASCAN_TARGET_<ident> (JSON: kind, name, config) with the contents of its
    _SECRET_FILE and _KEY_FILE, validated like a target sent to the API. Raises a code."""
    try:
        decl = json.loads(env[TARGET_ENV + ident])
    except ValueError:
        raise HTTPException(422, "invalid_declaration") from None
    if not isinstance(decl, dict) or decl.keys() - {"kind", "name", "config"}:
        raise HTTPException(422, "invalid_declaration")  # secrets come only from files
    files = {}
    for part, field in (("SECRET", "secret"), ("KEY", "private_key")):
        if path := env.get(f"{TARGET_ENV}{ident}_{part}_FILE"):
            try:
                text = Path(path).read_text(encoding="utf-8")
            except OSError, UnicodeDecodeError:
                raise HTTPException(422, f"{field}_file_unreadable") from None
            # a secret file ends with the newline an editor or `echo` adds; a key keeps it
            files[field] = text.removesuffix("\n").removesuffix("\r") if part == "SECRET" else text
    try:
        body = TargetIn.model_validate(decl | files)
    except ValidationError:
        raise HTTPException(422, "invalid_config") from None
    body.config = check_config(body.kind, body.config)
    if body.private_key:
        check_key(body.kind, body.private_key, body.secret)
    return body


def provision(engine: Engine, secret_key: bytes, env: Mapping[str, str] = os.environ) -> None:
    """Sync the targets declared by IMMASCAN_TARGET_<ID> into the DB at start; their secrets are
    sealed like typed ones (so a worker needs no files). A bad declaration is skipped and logged
    with its ID and a code, never a value; its stored row stays. A row whose variable is gone
    becomes an ordinary target: nothing is deleted.
    shortcut: `check_config` resolves each declared host here, which delays the start while DNS
    is slow; move the check to first use if that ever shows."""
    ids = {k.removeprefix(TARGET_ENV) for k in env if k.startswith(TARGET_ENV)} - {""}
    files = {i for i in ids if i.endswith(("_SECRET_FILE", "_KEY_FILE"))}
    ids -= files
    for f in files:  # a typo in the ID would otherwise look like a wrong password
        if f.rsplit("_", 2)[0] not in ids:
            log.warning("export target file variable without a target: %s", TARGET_ENV + f)
    with Session(engine) as db:
        gone = select(ExportTarget).where(
            ExportTarget.provisioned.is_not(None), ExportTarget.provisioned.not_in(ids)
        )
        for old in db.scalars(gone):
            old.provisioned = None
        for ident in sorted(ids):
            try:
                with db.begin_nested():  # a failed one leaves no half-written row
                    _provision_one(db, secret_key, ident, env)
            except HTTPException as e:
                log.warning("export target %s from the environment skipped: %s", ident, e.detail)
            except Exception as e:  # never stops the start; the message may hold secret material
                log.warning(
                    "export target %s from the environment skipped: %s", ident, type(e).__name__
                )
        db.commit()


def _provision_one(db: Session, secret_key: bytes, ident: str, env: Mapping[str, str]) -> None:
    body = _declared(ident, env)
    mine = select(ExportTarget).where(ExportTarget.provisioned == ident)
    row = db.scalar(mine) or ExportTarget(provisioned=ident)
    db.add(row)
    cfg = body.config
    same = (row.kind, row.config.get("host"), row.config.get("port")) if row.config else ()
    if cfg.get("host_key") is None and same == ("sftp", cfg.get("host"), cfg.get("port")):
        cfg["host_key"] = row.config.get("host_key")  # the pin of the same server stays
    row.kind, row.name, row.config = body.kind, body.name, cfg
    row.secret = vault.seal(secret_key, body.secret) if body.secret else None
    row.private_key = vault.seal(secret_key, body.private_key) if body.private_key else None
    log.info("export target %s from the environment: %s", ident, body.kind)


# --- worker --------------------------------------------------------------------------------


def run_export(payload: dict[str, Any]) -> None:
    """Job handler: send every not-yet-done export of the job; failures stay retryable (job retry)
    and are recorded per photo as codes."""
    settings = Settings.from_env()
    key = auth.load_secret_key(settings.data / "secret.key")
    engine = make_engine(settings.data / "immascan.db")
    try:
        with Session(engine) as db:
            rows = list(
                db.scalars(
                    select(Export).where(
                        Export.id.in_(payload["export_ids"]), Export.status != "done"
                    )
                )
            )
            failed = _send(
                db, settings.data, key, rows, payload.get("options", {}), payload.get("_job")
            )
            ids = db.scalars(select(Export.photo_id).where(Export.id.in_(payload["export_ids"])))
            after_export(db, settings.data, list(ids))
    finally:
        engine.dispose()
    if failed:
        raise jobs.JobError("export_failed")


def _fail(db: Session, e: Export, code: str) -> None:
    e.status, e.error, e.finished_at = "failed", code, now()
    db.commit()


def _send(
    db: Session,
    data: Path,
    key: bytes,
    rows: list[Export],
    options: dict[str, Any],
    job: list[str] | None = None,
) -> int:
    failed = 0
    sent = 0

    def step(n: int = 1) -> None:  # after each photo's commit; not cancellable, so result unused
        nonlocal sent
        sent += n
        jobs.report({"_job": job} if job else {}, sent / len(rows))

    template = setting(db, "filename_template", DEFAULT_TEMPLATE)
    db_quality = setting(db, "jpeg_quality", DEFAULT_QUALITY)
    for target_id in {r.target_id for r in rows}:
        mine = [r for r in rows if r.target_id == target_id]
        try:
            target = db.get(ExportTarget, target_id)
            if target is None:
                raise TransportError("target_gone")
            transport = open_transport(target, key, db)
        except Exception as ex:
            code = str(ex) if isinstance(ex, TransportError) else "connect_failed"
            log.warning("export target %s unreachable: %s", target_id, code)
            for r in mine:
                r.attempts += 1
                _fail(db, r, code)
            failed += len(mine)
            step(len(mine))
            continue
        with transport:
            for e in mine:
                e.status, e.attempts, e.error = "running", e.attempts + 1, None
                db.commit()
                try:
                    _send_one(db, data, transport, e, options, template, db_quality)
                except Exception as ex:
                    code = str(ex) if isinstance(ex, TransportError) else "upload_failed"
                    if isinstance(ex, metadata.MetadataError):
                        code = "metadata_failed"
                    log.warning("export %s failed: %s", e.id, code)
                    _fail(db, e, code)
                    failed += 1
                step()
    return failed


def _send_one(
    db: Session,
    data: Path,
    t: Transport,
    e: Export,
    options: dict[str, Any],
    template: str,
    db_quality: int,
) -> None:
    tiff = options.get("format") == "tiff"
    # shortcut: temp files live in /tmp (tmpfs in the compose example, so RAM; on the data volume in
    # low-memory mode); a lossless send holds at most two full-size TIFFs there at once. Move it
    # under /data for everyone if a Pi runs short.
    with tempfile.TemporaryDirectory(prefix="immascan-export-") as tmp:
        with lowmem.room():  # per photo, not per job: a login need not wait for the uploads
            photo = db.get(Photo, e.photo_id)
            if photo is None:
                raise TransportError("photo_gone")
            base = filename(template, photo)
            faces = [] if options.get("strip_faces") else named_faces(db, photo.id)
            fmt = "tiff" if tiff else "jpeg"
            out = export_file(
                data, photo, options.get("jpeg_quality"), db_quality, Path(tmp), faces, fmt
            )
            if not (photo.phash and photo.dhash) or photo.embedding_model != embeddings.MODEL_ID:
                # render pending or failed (or made without the model): hash what is sent
                small = pyvips.Image.thumbnail(str(out), restore.HASH_SIDE).colourspace("srgb")
                rgb = np.ascontiguousarray(small.numpy()[..., :3])
                if not (photo.phash and photo.dhash):
                    photo.phash, photo.dhash = restore.hashes(rgb)
                if (turns := embeddings.embed(rgb)) is not None:
                    photo.embedding = turns[0].tobytes()
                    photo.embedding_model = embeddings.MODEL_ID
        # a retry reuses the name its failed attempt chose, so a file that did land is overwritten
        name = e.remote_ref or unique(t, base, ".tif" if tiff else ".jpg", photo.id)
        e.remote_ref = name
        db.commit()
        # Immich drops a second asset with the same ident as a duplicate: the TIFF needs its own
        ref = t.put(
            out, name, created=created_at(photo), ident=f"{photo.id}-tiff" if tiff else photo.id
        )
        out.unlink()
        if options.get("include_master"):  # a tagged copy; the stored master stays untouched
            master = data / photo.master_path
            tagged = Path(tmp) / f"master{master.suffix}"
            version = Settings.from_env().version
            metadata.write(master, tagged, photo, faces, version=version, master=True)
            t.put(
                tagged,
                f"{Path(name).stem}-master{master.suffix}",
                created=created_at(photo),
                ident=f"{photo.id}-master",
            )
    # the target has confirmed everything above
    e.status, e.remote_ref, e.error, e.finished_at = "done", ref, None, now()
    photo.status, photo.exported_at = "exported", now()
    orientation_debug.settle(db, [photo])
    if (
        photo.phash
        and photo.dhash
        and not db.scalar(
            select(ExportHash.id).where(
                ExportHash.phash == photo.phash, ExportHash.dhash == photo.dhash
            )
        )
    ):
        db.add(
            ExportHash(
                phash=photo.phash,
                dhash=photo.dhash,
                embedding=photo.embedding,
                embedding_model=photo.embedding_model,
                label=name,
            )
        )
    db.commit()
    ocr_debug.settle(db, [photo], "done")


jobs.HANDLERS["export"] = (
    run_export  # workers get the function itself, the registry is the parent's
)


# --- API -----------------------------------------------------------------------------------

router = APIRouter(prefix="/api", tags=["export"], dependencies=[Depends(auth.require_session)])


SECRET = Field(default=None, repr=False, max_length=4096)  # password / API key / passphrase
KEY = Field(default=None, repr=False, max_length=16384)  # SFTP private key (OpenSSH or PEM)


class TargetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["folder", "smb", "ftp", "sftp", "immich"]
    name: str = Field(min_length=1, max_length=100)
    config: dict[str, Any]
    secret: str | None = SECRET  # write-only, like private_key
    private_key: str | None = KEY


class TargetPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    config: dict[str, Any] | None = None
    secret: str | None = SECRET
    private_key: str | None = KEY


class TargetOut(BaseModel):
    id: str
    kind: str
    name: str
    config: dict[str, Any]
    has_secret: bool  # the secret itself is never returned
    has_key: bool  # nor the key
    provisioned: bool  # declared by IMMASCAN_TARGET_<ID>: read-only here


def out(t: ExportTarget) -> TargetOut:
    return TargetOut(
        id=t.id,
        kind=t.kind,
        name=t.name,
        config=t.config,
        has_secret=bool(t.secret),
        has_key=bool(t.private_key),
        provisioned=t.provisioned is not None,
    )


def get_target(db: Session, target_id: str, *, change: bool = False) -> ExportTarget:
    if (t := db.get(ExportTarget, target_id)) is None:
        raise HTTPException(404, "target_not_found")
    if change and t.provisioned is not None:  # its secret stays bound to the declared endpoint
        raise HTTPException(409, "target_provisioned")
    return t


def check_key(kind: str, key: str, passphrase: str | None) -> None:
    """A private key is for SFTP only and must open with the passphrase sent alongside."""
    if kind != "sftp":
        raise HTTPException(422, "invalid_config")
    try:
        transports.load_key(key, passphrase)
    except TransportError as e:
        raise HTTPException(422, str(e)) from None


@router.get("/targets")
def list_targets(db: Db) -> list[TargetOut]:
    return [out(t) for t in db.scalars(select(ExportTarget).order_by(ExportTarget.id))]


@router.post("/targets", status_code=201)
def create_target(body: TargetIn, db: Db, request: Request) -> TargetOut:
    t = ExportTarget(kind=body.kind, name=body.name, config=check_config(body.kind, body.config))
    if body.private_key:
        check_key(body.kind, body.private_key, body.secret)
        t.private_key = vault.seal(request.app.state.secret_key, body.private_key)
    if body.secret:
        t.secret = vault.seal(request.app.state.secret_key, body.secret)
    db.add(t)
    db.commit()
    return out(t)


@router.patch("/targets/{target_id}")
def patch_target(target_id: str, body: TargetPatch, db: Db, request: Request) -> TargetOut:
    t = get_target(db, target_id, change=True)
    key = request.app.state.secret_key
    if body.name:
        t.name = body.name
    if body.config is not None:
        cfg = check_config(t.kind, body.config)
        moved = (t.config.get("host"), t.config.get("port")) != (cfg.get("host"), cfg.get("port"))
        if t.kind == "sftp" and (moved or "host_key" not in body.config):
            # another server pins again on the next connect; an edit that leaves it keeps the pin
            cfg["host_key"] = None if moved else t.config.get("host_key")
        # the stored secret must not be sendable to a server the caller picks: whatever decides
        # where or as whom it is presented needs the secret to be supplied again
        # (for a stored key that is the key itself: a passphrase alone proves nothing)
        keys = (*ENDPOINT, "path") if t.kind == "smb" else ENDPOINT
        # a new key on a password target also passes: the stored password is dropped with it
        sent = body.private_key if t.private_key else body.secret or body.private_key
        stored = t.private_key or t.secret
        if stored and not sent and any(t.config.get(k) != cfg.get(k) for k in keys):
            raise HTTPException(422, "secret_required")
        t.config = cfg
    if body.private_key:  # a new key replaces the password: `secret` becomes its passphrase
        check_key(t.kind, body.private_key, body.secret)
        t.private_key, t.secret = vault.seal(key, body.private_key), None
    elif body.secret and t.private_key:  # a new passphrase must open the stored key
        with contextlib.suppress(InvalidToken):  # unreadable: the next connect says so
            check_key(t.kind, vault.unseal(key, t.private_key), body.secret)
    if body.secret:
        t.secret = vault.seal(key, body.secret)
    db.commit()
    return out(t)


@router.delete("/targets/{target_id}", status_code=204)
def delete_target(target_id: str, db: Db) -> None:
    db.delete(get_target(db, target_id, change=True))
    db.commit()


class TargetTest(BaseModel):
    ok: bool
    error: str | None = None


@router.get("/targets/folder-root")
def folder_root() -> TargetTest:
    """Whether Folder targets can write: the export root is mounted and writable."""
    root = Settings.from_env().export_root
    if not root.is_dir():
        return TargetTest(ok=False, error="export_root_missing")
    if not os.access(root, os.W_OK | os.X_OK):
        return TargetTest(ok=False, error="folder_not_writable")
    return TargetTest(ok=True)


@router.post("/targets/{target_id}/test")
def test_target(target_id: str, db: Db, request: Request) -> TargetTest:
    t = get_target(db, target_id)
    try:
        open_transport(t, request.app.state.secret_key, db).close()
    except Exception as ex:
        code = str(ex) if isinstance(ex, TransportError) else "connect_failed"
        return TargetTest(ok=False, error=code)
    return TargetTest(ok=True)


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")
    jpeg_quality: int | None = Field(default=None, ge=1, le=100)
    format: Literal["jpeg", "tiff"] = "jpeg"  # tiff: lossless, made from the master
    include_master: bool = False
    strip_faces: bool = False  # no face regions, person names or People keywords in the file


class ExportIn(BaseModel):
    photo_ids: list[str] = Field(min_length=1, max_length=2000)
    target_id: str
    options: Options = Options()


class ExportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    photo_id: str
    target_id: str
    status: str
    attempts: int
    error: str | None
    remote_ref: str | None
    finished_at: str | None


class ExportJob(BaseModel):
    job_id: str
    exports: list[ExportOut]


@router.post("/exports", status_code=202)
def create_exports(body: ExportIn, db: Db) -> ExportJob:
    get_target(db, body.target_id)
    photo_ids = list(dict.fromkeys(body.photo_ids))
    ok = set(
        db.scalars(
            select(Photo.id).where(Photo.id.in_(photo_ids), Photo.status.in_(["ready", "exported"]))
        )
    )
    if ok != set(photo_ids):
        raise HTTPException(409, "photo_not_ready")
    rows = [Export(photo_id=pid, target_id=body.target_id) for pid in photo_ids]
    db.add_all(rows)
    db.flush()
    job = Job(
        kind="export",
        payload={"export_ids": [r.id for r in rows], "options": body.options.model_dump()},
    )
    db.add(job)
    db.commit()
    return ExportJob(job_id=job.id, exports=[ExportOut.model_validate(r) for r in rows])


class ExportPage(BaseModel):
    items: list[ExportOut]
    next_cursor: str | None


@router.get("/exports")
def list_exports(
    db: Db,
    limit: Annotated[int, Query(ge=1, le=2000)] = 50,
    cursor: str | None = None,
    status: Literal["queued", "running", "done", "failed"] | None = None,
    job_id: str | None = None,
) -> ExportPage:
    stmt = select(Export).order_by(Export.id.desc()).limit(limit + 1)
    if job_id:
        if (job := db.get(Job, job_id)) is None or job.kind != "export":
            raise HTTPException(404, "job_not_found")
        stmt = stmt.where(Export.id.in_(job.payload["export_ids"]))
    if cursor:
        stmt = stmt.where(Export.id < cursor)
    if status:
        stmt = stmt.where(Export.status == status)
    rows = list(db.scalars(stmt))
    page = rows[:limit]
    return ExportPage(
        items=[ExportOut.model_validate(r) for r in page],
        next_cursor=page[-1].id if len(rows) > limit else None,
    )


class Candidate(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    index: int
    status: str
    date_kind: str
    date_from: str | None
    date_text: str | None
    place_name: str | None


@router.get("/exports/candidates")
def candidates(db: Db) -> list[Candidate]:
    """Photos that can be sent: `ready` first, then ones already exported (to send elsewhere)."""
    # shortcut: no paging, one family's staging area is a few hundred photos; page it when not
    rows = db.scalars(
        select(Photo)
        .where(Photo.status.in_(["ready", "exported"]))
        .order_by(Photo.status.desc(), Photo.id)  # "ready" sorts after "exported", so desc
        .limit(2000)
    )
    return [Candidate.model_validate(p) for p in rows]
