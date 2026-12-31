"""Export targets, export jobs and the worker that sends photos to them."""

import contextlib
import hashlib
import json
import logging
import os
import posixpath
import re
import shutil
import string
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import numpy as np
import pyvips
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import Engine, func, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import ObjectDeletedError, StaleDataError
from starlette.exceptions import HTTPException

from immascan_api import (
    auth,
    embeddings,
    exiftool,
    imaging,
    jobs,
    lowmem,
    metadata,
    ocr_debug,
    orientation_debug,
    restore,
    transports,
    vault,
    video_export,
    video_scan,
)
from immascan_api.cleanup import after_export, setting
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine, now
from immascan_api.models import (
    Album,
    Export,
    ExportHash,
    ExportTarget,
    FaceSample,
    Job,
    JobStatus,
    KnownFile,
    Person,
    Photo,
    PhotoFace,
    PhotoOriginal,
    Scan,
    Video,
)
from immascan_api.photo_meta import DEFAULT_ALBUM, Format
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
NAME_BYTES = 120  # of a file name without what follows it; file systems take 255
MASTERS = (".tif", ".jpg", ".png")  # suffixes of the files `include_master` sends
SLICE_SECONDS = 60.0  # a send of thousands of photos lets other jobs run in between
IDLE_SECONDS = 5.0  # servers hang up on a connection that says nothing for some minutes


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
    A year or month date is the first day of it. A disc photo that goes out with its file's own
    date gives that to the second (local time, marked as UTC like every other)."""
    if (o := p.original) and o.taken_at and metadata.keeps_date(p):
        return f"{o.taken_at}+00:00"
    if p.date_kind == "none" or not p.date_from:
        return None
    y, m, d = [*p.date_from.split("-"), "01", "01"][:3]
    return f"{y}-{m}-{d[:2]}T00:00:00+00:00"


def filename(template: str, p: Photo) -> str:
    """Name without extension from `{date}`, `{place}`, `{seq}` (photo number within its scan);
    a bad template falls back to the default. Everything is reduced to safe characters; a long
    place is cut, never the number."""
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
        plain = plain and len(template.encode()) < NAME_BYTES / 2
    except ValueError:  # unbalanced braces
        plain = False
    template = template if plain else DEFAULT_TEMPLATE
    rest = fmt.vformat(template, (), values | {"place": ""})
    room = (NAME_BYTES - len(rest.encode())) // max(1, template.count("{place}"))
    place = values["place"].encode()[: max(0, room)].decode(errors="ignore")
    return slug(fmt.vformat(template, (), values | {"place": place}))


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
    strip_faces: bool = False,
) -> Path:
    """The file to upload, with the photo's date, place, description and keywords written in.
    JPEG: a render.jpg is copied unless a quality is asked for; otherwise `imaging.render`
    (master + rotation) is encoded. TIFF and PNG (lossless): always built from the master and the
    settings (`restore.process`, 8-bit sRGB), never from the stored JPEG render. `faces` are the
    named faces (normalised boxes on this oriented image). A disc photo keeps its camera's tags;
    `strip_faces` also takes the names out of those."""
    ext = {"tiff": ".tif", "png": ".png"}.get(fmt, ".jpg")
    plain = tmp / f"plain{ext}"
    # keep="icc": libvips would copy the texts of the master (a caption, an author) into the file
    if fmt == "tiff":
        restore.process(data, photo).tiffsave(
            str(plain), compression="deflate", predictor="horizontal", keep="icc"
        )
    elif fmt == "png":
        restore.process(data, photo).pngsave(str(plain), keep="icc")
    elif photo.render_path and quality is None:  # a render is already a rotated JPEG
        shutil.copyfile(data / photo.render_path, plain)
    else:  # carries the rotation; a master is never rotated itself
        imaging.render(data, photo).write_to_file(str(plain), Q=quality or db_quality)
    out = tmp / f"export{ext}"
    version = Settings.from_env().version
    if photo.original is None:
        metadata.write(plain, out, photo, faces, version=version)
    else:
        carry = data / photo.master_path
        metadata.write(
            plain, out, photo, faces, version=version, carry=carry, strip_faces=strip_faces
        )
    plain.unlink()  # /tmp is RAM in the compose example: one full-size copy at a time
    return out


def original_file(
    data: Path, photo: Photo, tmp: Path, faces: Sequence[metadata.Face], strip_faces: bool
) -> Path:
    """The file a disc photo came as, tagged: same picture data, format and quality."""
    master = data / photo.master_path
    out = tmp / f"original{master.suffix}"
    version = Settings.from_env().version
    return metadata.write_original(
        master, out, photo, faces, version=version, strip_faces=strip_faces
    )


def decide_colour(db: Session, data: Path, photo: Photo) -> None:
    """The colour choice of a disc photo that `photo_analyse` has not come to yet. Commits."""
    if photo.original and photo.colour is None:
        pick = restore.pick_colour(db, data, photo)
        # take the write lock, then look again: the user may have chosen meanwhile
        db.execute(update(Photo).where(Photo.id == photo.id).values(id=photo.id))
        db.refresh(photo)
        if photo.colour is None:
            photo.colour = pick
        db.commit()


def picture_file(
    db: Session,
    data: Path,
    photo: Photo,
    options: dict[str, Any],
    fmt: str,
    db_quality: int,
    tmp: Path,
) -> tuple[Path, list[metadata.Face], bool]:
    """The file that goes out for a photo, the faces written into it, and whether it is the
    disc file itself (`restore.untouched`)."""
    untouched = restore.untouched(photo)  # a disc photo: its file is sent, in its format
    strip = bool(options.get("strip_faces"))
    # the names in a disc photo's own tags are compared with ours, so those are passed on
    faces = [] if strip and photo.original is None else named_faces(db, photo.id)
    if untouched:
        out = original_file(data, photo, tmp, faces, strip)
    else:
        quality = options.get("jpeg_quality")
        out = export_file(data, photo, quality, db_quality, tmp, faces, fmt, strip)
    return out, faces, untouched


def master_file(
    data: Path, photo: Photo, tmp: Path, faces: Sequence[metadata.Face], strip_faces: bool
) -> Path:
    """A tagged copy of the master; the stored one stays untouched."""
    if photo.original is not None:
        return original_file(data, photo, tmp, faces, strip_faces)
    stored = data / photo.master_path
    out = tmp / f"master{stored.suffix}"
    version = Settings.from_env().version
    metadata.write(stored, out, photo, faces, version=version, master=True)
    return out


def own_stems(base: str, photo_id: str) -> tuple[str, str, str]:
    return base, f"{base}-{photo_id[-6:]}", f"{base}-{photo_id}"


def unique(
    db: Session,
    t: Transport,
    e: Export,
    base: str,
    ext: str,
    master: bool,
    sidecar: bool | None = None,
) -> str:
    """`base.ext`, or `base-<photo id tail>.ext` when the target already has a file of that name.
    Sending again overwrites the second form if this photo wrote it, else (the ends of two ids can
    be the same) the whole id is in the name. `master`: the name of the master must not be another's
    either, nor that of the XMP file for a video. `sidecar`: a video, sent with one or without."""
    plain, short, full = own_stems(base, e.photo_id)
    done = db.scalars(
        select(Export).where(
            Export.photo_id == e.photo_id, Export.target_id == e.target_id, Export.status == "done"
        )
    )
    sent = [(Path(x.remote_ref or ""), x.size) for x in done]  # with its folder for SFTP
    for stem in (plain, short):
        name = f"{stem}{ext}"
        if t.exists(name) and (
            stem == plain
            or not any(ref.name == name and size in (None, t.size(name)) for ref, size in sent)
        ):
            continue
        if sidecar is not None and (there := t.size(f"{name}.xmp")) is not None:
            ours = own_sidecars(db, e, name)
            if there not in ours and (sidecar or not ours):  # else `drop_sidecar` says so
                continue
        may_be_anothers = master and not any(ref.stem == stem for ref, _ in sent)
        if not (may_be_anothers and any(t.exists(f"{stem}-master{x}") for x in MASTERS)):
            return name
    return f"{full}{ext}"


def own_sidecars(db: Session, e: Export, name: str) -> set[int]:
    """The sizes of the sidecars that the exports of this photo to this target sent with `name`."""
    rows = db.scalars(
        select(Export).where(
            Export.photo_id == e.photo_id,
            Export.target_id == e.target_id,
            Export.sidecar.is_not(None),
        )
    )
    return {x.sidecar or 0 for x in rows if Path(x.remote_ref or "").name == name}


def drop_sidecar(db: Session, t: Transport, e: Export, name: str) -> None:
    """Remove the sidecar an earlier send left beside `name`: it may hold a name that the user took
    back. One that is not as we sent it (photo programs write there too) is for the user to look
    at."""
    if not (ours := own_sidecars(db, e, name)) or (there := t.size(f"{name}.xmp")) is None:
        return
    if there not in ours:
        raise TransportError("old_file_left")
    t.remove(f"{name}.xmp")


def one_place(a: ExportTarget, b: ExportTarget) -> bool | None:
    """Whether two targets are the same folder; None when that cannot be told."""
    if a.id == b.id:
        return True
    if "immich" in (a.kind, b.kind):  # keeps no names
        return False
    if a.kind != b.kind:  # one NAS by two protocols
        return None
    if any(a.config.get(k) != b.config.get(k) for k in ENDPOINT):  # one machine by two names
        return None
    if a.kind == "folder":
        root = Settings.from_env().export_root
        try:
            x, y = safe_dir(root, a.config["path"]), safe_dir(root, b.config["path"])
            if x.exists() and y.exists():
                return x.samefile(y)
        except TransportError, OSError:  # leads outside by now
            return None
        return None if x != y and str(x).casefold() == str(y).casefold() else x == y
    one, two = (str(x.config.get("path", "")).replace("\\", "/") for x in (a, b))
    if a.kind == "smb":  # always below the share
        one, two = one.lstrip("/"), two.lstrip("/")
    if one.startswith("/") != two.startswith("/"):  # absolute, and below the login's folder
        return None
    one, two = posixpath.normpath(one), posixpath.normpath(two)
    if one != two and one.casefold() == two.casefold():  # the server may tell them apart
        return None
    return one == two


def others_with(db: Session, e: Export, old: str, master: bool) -> list[tuple[Export, bool | None]]:
    """Exports, done or still open, that may stand for the files `e` left under the name `old`,
    with whether they went to the same place for sure."""
    target, stem = db.get_one(ExportTarget, e.target_id), Path(old).stem
    rows = db.execute(
        select(Export, ExportTarget)
        .join(ExportTarget, ExportTarget.id == Export.target_id)
        .where(Export.id != e.id, Export.status != "failed")
        .where(func.instr(Export.remote_ref, stem) > 0)
    )
    found: list[tuple[Export, bool | None]] = []
    for row, its in rows:
        name = Path(row.remote_ref or "")  # with its folder for SFTP
        if name.name == old:
            # with another size, `e` wrote over it later
            mine = None not in (row.size, e.size) and row.size != e.size
        else:
            mine = not (master and name.stem == stem)  # of another format, with its master
        if not mine and (same := one_place(target, its)) is not False:
            # no size: from before m36, or its target was changed since
            found.append((row, same if row.size is not None else None))
    return found


def name_for(
    db: Session,
    t: Transport,
    e: Export,
    base: str,
    ext: str,
    master: bool,
    sidecar: bool | None = None,
) -> str:
    """The name to send `e` under. What an earlier attempt left at the target goes first: the photo
    may have lost the date or place in that name since. It is ours only if it has the size noted
    then: the name of a failed photo is free, so another photo may have taken it, or this one in
    another export (`others_with`). `master`: the job sends that too. `sidecar`: see `unique`."""
    new = unique(db, t, e, base, ext, master, sidecar)
    old, there = e.remote_ref, t.size(e.remote_ref) if e.remote_ref else None
    if not old or there is None or (e.size is not None and e.size != there):
        if sidecar is not None and old and old != new and not others_with(db, e, old, master):
            drop_sidecar(db, t, e, old)  # it died between the sidecar and the video
        return new
    others = others_with(db, e, old, master)
    if old in [f"{stem}{ext}" for stem in own_stems(base, e.photo_id)] and (
        others or e.size is None
    ):
        # `put` exchanges it once the new one is there
        return old if all(o.photo_id == e.photo_id for o, _ in others) else new
    if any(same and Path(o.remote_ref or "").name == old for o, same in others):
        return new  # that file is the other export's now
    if e.size is None or not all(same for _, same in others):
        raise TransportError("old_file_left")
    if master and not others:  # else the masters belong to an export of another format
        for name in (f"{Path(old).stem}-master{x}" for x in MASTERS):
            if t.size(name) is not None:
                t.remove(name)
    if sidecar is not None:
        drop_sidecar(db, t, e, old)
    t.remove(old)  # last: it proves that the masters and the sidecar are ours
    return unique(db, t, e, base, ext, master, sidecar)


def forget_sizes(db: Session, target: ExportTarget) -> None:
    """The settings of the target change: what was sent before may be somewhere else, so it proves
    nothing about the files there now."""
    of_target = update(Export).where(Export.target_id == target.id)
    db.execute(of_target.values(size=None))
    db.execute(of_target.where(Export.sidecar.is_not(None)).values(sidecar=0))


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
    if row.config and (row.kind, row.config) != (body.kind, cfg):
        forget_sizes(db, row)
    row.kind, row.name, row.config = body.kind, body.name, cfg
    row.secret = vault.seal(secret_key, body.secret) if body.secret else None
    row.private_key = vault.seal(secret_key, body.private_key) if body.private_key else None
    log.info("export target %s from the environment: %s", ident, body.kind)


# --- worker --------------------------------------------------------------------------------


def _requeue_failed(db: Session, payload: dict[str, Any]) -> None:
    """The failed exports of the job are sent again, without those that wait for a yes."""
    db.execute(
        update(Export)
        .where(Export.id.in_(payload["export_ids"]), Export.status == "failed")
        .where(func.coalesce(Export.error, "") != video_export.HELD)
        .values(status="queued")
    )


def _retry(db: Session, payload: dict[str, Any]) -> None:
    """The user's retry of the whole job (`jobs.ON_RETRY`)."""
    _requeue_failed(db, payload)
    mine = select(Export.status).where(Export.id.in_(payload["export_ids"]))
    if set(db.scalars(mine.where(Export.status != "done"))) == {"failed"}:
        raise HTTPException(409, "nothing_to_retry")


def run_export(payload: dict[str, Any]) -> None:
    """Job handler: send the open exports of the job, `SLICE_SECONDS` of them at a time; failures
    are recorded per photo as codes and go again when the user retries the job."""
    settings = Settings.from_env()
    key = auth.load_secret_key(settings.data / "secret.key")
    engine = make_engine(settings.data / "immascan.db")
    export_ids = payload["export_ids"]
    try:
        with Session(engine) as db:
            if not payload.get("sliced"):
                # first slice. A job from before m36 may be a retry that still waits, whose
                # failed rows no ON_RETRY has put back.
                _requeue_failed(db, payload)
                _sweep(db, settings.data, payload.get("_job"))
                if (own := payload.get("_job")) and (job := db.get(Job, own[0])):
                    job.payload = {**job.payload, "sliced": True}
                db.commit()
            rows = list(
                db.scalars(
                    select(Export)
                    .where(Export.id.in_(export_ids), Export.status.in_(["queued", "running"]))
                    # one left `running` may have killed the worker: the others go first
                    .order_by(Export.status == "running", Export.id)
                )
            )
            more = _send(
                db, settings.data, key, rows, payload.get("options", {}), payload.get("_job"),
                total=len(export_ids),
            )  # fmt: skip
            mine = Export.id.in_(export_ids)
            after_export(db, settings.data, list(db.scalars(select(Export.photo_id).where(mine))))
            failed = db.scalar(select(func.count()).where(mine, Export.status == "failed"))
    finally:
        engine.dispose()
    if more:
        raise jobs.Again
    if failed:
        raise jobs.JobError("export_failed")


def _sweep(db: Session, data: Path, job: list[str] | None) -> None:
    """The work folders of a worker that was killed: a video and its copies."""
    if not (folders := list((data / "work").glob("export-*"))):
        return
    others = select(Job).where(Job.kind == "export", Job.status == JobStatus.RUNNING)
    if job:
        others = others.where(Job.id != job[0])
    in_use = {f"export-{i}" for j in db.scalars(others) for i in j.payload["export_ids"]}
    for folder in folders:
        if folder.name not in in_use:
            shutil.rmtree(folder, ignore_errors=True)


class Unreachable(TransportError):
    """The target went away between two uploads."""


class Line:
    """The connection to a target. One that lay idle while something was prepared is replaced."""

    def __init__(self, connect: Callable[[], Transport]) -> None:
        self.connect, self.transport, self.used = connect, connect(), time.monotonic()

    def get(self) -> Transport:
        if time.monotonic() - self.used > IDLE_SECONDS:
            self.transport.close()
            try:
                self.transport = self.connect()
            except ObjectDeletedError:
                raise
            except Exception as ex:
                code = str(ex) if isinstance(ex, TransportError) else "connect_failed"
                raise Unreachable(code) from None
            self.used = time.monotonic()
        return self.transport

    def put(self, *args: Any, **kwargs: Any) -> str:
        ref = self.get().put(*args, **kwargs)
        self.used = time.monotonic()
        return ref

    def close(self) -> None:
        self.transport.close()


def _unreached(db: Session, rows: Iterable[Export], code: str) -> None:
    for r in rows:
        with contextlib.suppress(ObjectDeletedError):
            r.attempts += 1
            _fail(db, r, code)


def _fail(db: Session, e: Export, code: str) -> None:
    e.status, e.error, e.finished_at, e.agreed = "failed", code, now(), None
    try:
        db.commit()
    except StaleDataError, ObjectDeletedError:  # the user deleted its photo meanwhile
        db.rollback()


def _send(
    db: Session,
    data: Path,
    key: bytes,
    rows: list[Export],
    options: dict[str, Any],
    job: list[str] | None = None,
    *,
    total: int,
) -> bool:
    """Whether some of `rows` are left for the next slice, or go again. `total`: exports of
    the whole job."""
    end = time.monotonic() + SLICE_SECONDS
    sent, waiting = total - len(rows), False

    def step(n: int = 1) -> None:  # after each photo's commit; not cancellable, so result unused
        nonlocal sent
        sent += n
        jobs.report({"_job": job} if job else {}, sent / total)

    template = setting(db, "filename_template", DEFAULT_TEMPLATE)
    db_quality = setting(db, "jpeg_quality", DEFAULT_QUALITY)
    for target_id in {r.target_id for r in rows}:
        mine = [r for r in rows if r.target_id == target_id]
        try:
            target = db.get(ExportTarget, target_id)
            if target is None:
                raise TransportError("target_gone")
            line = Line(partial(open_transport, target, key, db))
        except Exception as ex:
            code = str(ex) if isinstance(ex, TransportError) else "connect_failed"
            log.warning("export target %s unreachable: %s", target_id, code)
            _unreached(db, mine, code)
            step(len(mine))
            continue
        with contextlib.closing(line), exiftool.keep():
            for i, (e, export_id) in enumerate([(r, r.id) for r in mine]):
                if time.monotonic() >= end and sent > total - len(rows):  # one at least
                    return True
                try:
                    agreed = e.agreed  # used up with this
                    e.status, e.attempts = "running", e.attempts + 1
                    e.error, e.agreed = None, None
                    db.commit()
                    _send_one(db, data, line, e, options, template, db_quality, agreed)
                    if e.status == "queued":
                        waiting = True
                        continue
                except StaleDataError, ObjectDeletedError:
                    db.rollback()  # the user deleted the photo meanwhile, and its export with it
                    log.info("export %s is gone with its photo", export_id)
                except Exception as ex:
                    code = str(ex) if isinstance(ex, TransportError) else "upload_failed"
                    if isinstance(ex, metadata.MetadataError):
                        code = "metadata_failed"
                    log.warning("export %s failed: %s", export_id, code)
                    _fail(db, e, code)
                    if isinstance(ex, Unreachable):  # no preparing for nothing
                        _unreached(db, mine[i + 1 :], code)
                        step(len(mine) - i)
                        break
                step()
    return waiting


def _content(db: Session, photo: Photo) -> list[Any]:
    """What the file that is sent for `photo` is made from."""
    fields = (
        "master_path", "rotation", "colour", "dust", "date_kind", "date_from", "date_to",
        "date_text", "date_from_album", "place_name", "lat", "lon", "place_from_album",
        "description",
    )  # fmt: skip
    of_file = ("taken_at", "lat", "lon", "hint_open", "date_settled", "place_settled")
    found = [getattr(photo, f) for f in fields]
    if photo.original:
        found += [getattr(photo.original, f) for f in of_file]
    return [*found, named_faces(db, photo.id)]


def _digest(content: list[Any], strip: bool) -> str:
    return hashlib.sha256(repr((content, strip)).encode()).hexdigest()


def _goes_again(db: Session, e: Export, photo: Photo, content: list[Any]) -> bool:
    """Whether the photo is not `content` any more. Then its export waits for the next slice."""
    db.expire_all()
    if _content(db, photo) == content:
        return False
    log.info("photo %s was changed during its send and goes again", photo.id)
    e.status, e.attempts = "queued", e.attempts - 1  # nothing failed
    db.commit()
    return True


def _send_one(
    db: Session,
    data: Path,
    line: Line,
    e: Export,
    options: dict[str, Any],
    template: str,
    db_quality: int,
    agreed: str | None = None,
) -> None:
    if (photo := db.get(Photo, e.photo_id)) and photo.media == "video":
        _send_video(db, data, line, e, photo, bool(options.get("strip_faces")), template, agreed)
        return
    # shortcut: temp files live in /tmp (tmpfs in the compose example, so RAM; on the data volume in
    # low-memory mode); a lossless send holds at most two full-size files there at once. Move it
    # under /data for everyone if a Pi runs short.
    with tempfile.TemporaryDirectory(prefix="immascan-export-") as tmp:
        with lowmem.room():  # per photo, not per job: a login need not wait for the uploads
            photo = db.get(Photo, e.photo_id)
            if photo is None:
                raise TransportError("photo_gone")
            decide_colour(db, data, photo)
            content, base = _content(db, photo), filename(template, photo)
            # a row from before m41 has none: that of its job counts
            fmt = e.format or options.get("format") or "jpeg"
            strip = bool(options.get("strip_faces"))
            out, faces, untouched = picture_file(
                db, data, photo, options, fmt, db_quality, Path(tmp)
            )
            if not (photo.phash and photo.dhash) or photo.embedding_model != embeddings.MODEL_ID:
                # render pending or failed (or made without the model): hash what is sent
                if lowmem.active():
                    exiftool.rest()  # its memory is for the model
                if untouched:
                    small = restore.preview_small(data, photo)
                else:
                    small = pyvips.Image.thumbnail(str(out), restore.HASH_SIDE).colourspace("srgb")
                rgb = np.ascontiguousarray(small.numpy()[..., :3])
                if not (photo.phash and photo.dhash):
                    photo.phash, photo.dhash = restore.hashes(rgb)
                if (turns := embeddings.embed(rgb)) is not None:
                    photo.embedding = turns[0].tobytes()
                    photo.embedding_model = embeddings.MODEL_ID
        db.commit()
        if _goes_again(db, e, photo, content):
            return
        master = bool(options.get("include_master"))
        name = name_for(db, line.get(), e, base, out.suffix, master)
        e.remote_ref, e.size = name, out.stat().st_size  # before the send: it may die right after
        db.commit()
        # Immich drops a second asset with the same ident: TIFF and PNG have their own
        ident = photo.id if untouched or fmt == "jpeg" else f"{photo.id}-{fmt}"
        ref = line.put(out, name, created=created_at(photo), ident=ident)
        out.unlink()
        if master and not untouched:
            with lowmem.room():
                tagged = master_file(data, photo, Path(tmp), faces, strip)
            line.put(
                tagged,
                f"{Path(name).stem}-master{tagged.suffix}",
                created=created_at(photo),
                ident=f"{photo.id}-master",
            )
    _confirmed(db, e, photo, ref, name, content)


def _send_video(
    db: Session,
    data: Path,
    line: Line,
    e: Export,
    photo: Photo,
    strip: bool,
    template: str,
    agreed: str | None,
) -> None:
    """As it is or as MP4 or MOV; the options for pictures do nothing. Its files are far too large
    for /tmp."""
    work = data / "work" / f"export-{e.id}"
    shutil.rmtree(work, ignore_errors=True)  # of an attempt that was killed
    work.mkdir(parents=True)
    try:
        content, base = _content(db, photo), filename(template, photo)
        names = [f.name for f in named_faces(db, photo.id)]
        with lowmem.room():
            ready = video_export.prepare(
                db, data, photo, names, work, strip=strip, retry=e.attempts > 1,
                agreed=agreed == _digest(content, strip),
            )  # fmt: skip
        db.commit()
        if _goes_again(db, e, photo, content):
            return
        side, t = ready.sidecar, line.get()
        name = name_for(db, t, e, base, ready.ending, False, sidecar=side is not None)
        drop_sidecar(db, t, e, name)
        if side and t.exists(f"{name}.xmp"):
            raise TransportError("old_file_left")
        e.remote_ref, e.size = name, ready.file.stat().st_size  # it may die right after
        e.sidecar = side.stat().st_size if side else None
        db.commit()
        created = created_at(photo)
        ref = line.put(ready.file, name, created=created, ident=photo.id, sidecar=side)
        _confirmed(db, e, photo, ref, name, content)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _confirmed(
    db: Session, e: Export, photo: Photo, ref: str, name: str, content: list[Any]
) -> None:
    """The target has everything of the photo, if it is still what the file was made from
    (`content`); else it is sent again."""
    # take the write lock, then look
    db.execute(update(Photo).where(Photo.id == e.photo_id).values(id=e.photo_id))
    if _goes_again(db, e, photo, content):
        return
    e.status, e.remote_ref, e.error, e.finished_at = "done", ref, None, now()
    photo.status, photo.exported_at = "exported", now()
    if photo.original:  # the next disc with this file does not bring it again
        known = {"why": "exported", "at": now()}
        db.execute(
            insert(KnownFile)
            .values(sha256=photo.original.sha256, **known)
            .on_conflict_do_update(index_elements=[KnownFile.sha256], set_=known)
        )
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
jobs.ON_RETRY["export"] = _retry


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
        if t.config != cfg:
            forget_sizes(db, t)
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
    # tiff, png: lossless, made from the master. None: as the scan says, else the album, else JPEG
    format: Format | None = None
    include_master: bool = False
    strip_faces: bool = False  # no face regions, person names or People keywords in the file


class ExportIn(BaseModel):
    photo_ids: list[str] = Field(min_length=1, max_length=10_000)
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


def formats_of(db: Session, photo_ids: list[str], chosen: str | None) -> dict[str, str | None]:
    """The format each of these photos goes out in (None: a video, as it is): the chosen one,
    else the scan's, else the album's, else JPEG. 409 unless every one is ready or exported."""
    of_album = Album.presets["export_format"].as_string()
    found = db.execute(
        select(Photo.id, Photo.media, func.coalesce(Scan.export_format, of_album, "jpeg"))
        .outerjoin(Scan, Scan.id == Photo.scan_id)
        .outerjoin(Album, Album.id == Photo.album_id)
        .where(Photo.id.in_(photo_ids), Photo.status.in_(["ready", "exported"]))
    )
    formats = {pid: None if media == "video" else chosen or its for pid, media, its in found}
    if formats.keys() != set(photo_ids):
        raise HTTPException(409, "photo_not_ready")
    return formats


@router.post("/exports", status_code=202)
def create_exports(body: ExportIn, db: Db) -> ExportJob:
    get_target(db, body.target_id)
    photo_ids = list(dict.fromkeys(body.photo_ids))
    formats = formats_of(db, photo_ids, body.options.format)
    # fixed here: a retry sends the same, whatever the scan or album says by then
    rows = [
        Export(photo_id=pid, target_id=body.target_id, format=formats[pid]) for pid in photo_ids
    ]
    db.add_all(rows)
    db.flush()
    job = Job(
        kind="export",
        payload={"export_ids": [r.id for r in rows], "options": body.options.model_dump()},
    )
    db.add(job)
    db.flush()
    # before the commit, which makes every row a query of its own
    out = ExportJob(job_id=job.id, exports=[ExportOut.model_validate(r) for r in rows])
    db.commit()
    return out


@router.post("/exports/{export_id}/retry", status_code=202)
def retry_export(export_id: str, db: Db) -> jobs.JobOut:
    """Send this one again. For an original that keeps what was taken back (`video_keeps_data`) this
    is the user's yes, for one send; nothing else gives it."""
    if (row := db.get(Export, export_id)) is None:
        raise HTTPException(404, "export_not_found")
    ids = func.json_each(Job.payload, "$.export_ids").table_valued("value")
    of_job = select(Job.id).where(
        Job.kind == "export", select(ids.c.value).where(ids.c.value == export_id).exists()
    )
    job = db.scalars(
        update(Job)
        .where(Job.id.in_(of_job), Job.status == JobStatus.FAILED)
        .values(
            status=JobStatus.QUEUED, progress=0.0, error=None, started_at=None, finished_at=None
        )
        .returning(Job)
    ).one_or_none()
    if job is None and db.scalar(select(Job.status).where(Job.id.in_(of_job))) != JobStatus.DONE:
        raise HTTPException(409, "job_not_failed")
    db.refresh(row)
    if job is None or row.status != "failed":
        raise HTTPException(409, "export_not_failed")
    row.status = "queued"
    if row.error == video_export.HELD:
        content = _content(db, db.get_one(Photo, row.photo_id))
        row.agreed = _digest(content, bool(job.payload.get("options", {}).get("strip_faces")))
    db.commit()
    return jobs.JobOut.model_validate(job)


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


class ExportSummary(BaseModel):
    queued: int
    running: int
    done: int
    failed: int
    held: int  # of those, the originals that wait for a yes: `POST /exports/{id}/retry`
    errors: list[ExportOut]  # the first 200 failed ones, `held` before the others


@router.get("/exports/summary")
def export_summary(db: Db, job_id: str) -> ExportSummary:
    """How far a send is, without a row per photo."""
    if (job := db.get(Job, job_id)) is None or job.kind != "export":
        raise HTTPException(404, "job_not_found")
    ids = job.payload["export_ids"]
    by_status = (
        select(Export.status, func.count()).where(Export.id.in_(ids)).group_by(Export.status)
    )
    counts = {status: n for status, n in db.execute(by_status)}
    failed = Export.id.in_(ids) & (Export.status == "failed")
    others = func.coalesce(Export.error, "") != video_export.HELD
    errors = db.scalars(select(Export).where(failed).order_by(others, Export.id).limit(200))
    open_ = {s: counts.get(s, 0) for s in ("queued", "running", "failed")}
    return ExportSummary(
        **open_,
        # rows go with their photo, which the automatic cleanup removes as soon as it was sent
        done=len(ids) - sum(open_.values()),
        held=db.scalar(select(func.count()).where(failed, Export.error == video_export.HELD)) or 0,
        errors=[ExportOut.model_validate(e) for e in errors],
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
    media: str
    looking: bool  # a video whose faces are still being searched
    digital: bool  # a disc photo: sent as its original file unless it was corrected


@router.get("/exports/candidates")
def candidates(db: Db, album: str | None = None) -> list[Candidate]:
    """Photos that can be sent: `ready` first, then ones already exported (to send elsewhere).
    `album` is an album id or `default`."""
    # shortcut: no paging, a small row per photo; page it above 10,000 (the limit of one send)
    stmt = (
        select(
            Photo.id, Photo.index, Photo.status, Photo.date_kind, Photo.date_from, Photo.date_text,
            Photo.place_name, PhotoOriginal.photo_id.is_not(None).label("digital"), Photo.media,
            func.coalesce(
                Video.scan.in_(("waiting", "running")) & Video.scan_faces & video_scan.comes(db),
                False,
            ).label("looking"),
        )
        .outerjoin(PhotoOriginal, PhotoOriginal.photo_id == Photo.id)
        .outerjoin(Video, Video.photo_id == Photo.id)
        .where(Photo.status.in_(["ready", "exported"]))
        .order_by(Photo.status.desc(), Photo.id)  # "ready" sorts after "exported", so desc
        .limit(10_000)
    )  # fmt: skip
    if album is not None:
        stmt = stmt.where(
            Photo.album_id.is_(None) if album == DEFAULT_ALBUM else Photo.album_id == album
        )
    return [Candidate.model_validate(row) for row in db.execute(stmt)]
