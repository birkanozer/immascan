"""Post-export cleanup (03-data-model, "Cleanup rules"): exported photos lose their files and rows;
people, face samples with crops and embeddings, export_hashes and places stay."""

import asyncio
import logging
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from immascan_api import auth, faces, jobs, lowmem, restore
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine
from immascan_api.models import Export, Job, Photo, Scan, Setting
from immascan_api.scans import preview_path

log = logging.getLogger(__name__)
DEFAULT_DAYS = 30
DAILY_SECONDS = 24 * 3600
HOURLY_SECONDS = 3600


def setting(db: Session, key: str, default: Any) -> Any:
    row = db.get(Setting, key)
    return default if row is None else row.value


def _unlink(data: Path, rel: str | None) -> None:
    """Delete `rel` below the data dir; anything resolving outside it is left alone."""
    if not rel:
        return
    path = (data / rel).resolve()
    if path.is_relative_to(data.resolve()):
        path.unlink(missing_ok=True)


def _rmtree(data: Path, rel: str) -> None:
    path = (data / rel).resolve()
    if path.is_relative_to(data.resolve()) and path != data.resolve():
        shutil.rmtree(path, ignore_errors=True)


def clear_photos(db: Session, data: Path, photo_ids: list[str], any_status: bool = False) -> int:
    """Remove the given photos if they are `exported` (any status with `any_status`: the user's
    delete) and the scans left without photos. Rows go first and are committed, files after:
    a crash leaves orphan files, never rows pointing at nothing. photo_faces cascade;
    face_samples.source_photo_id becomes null."""
    stmt = select(Photo).where(Photo.id.in_(photo_ids))
    photos = list(db.scalars(stmt if any_status else stmt.where(Photo.status == "exported")))
    files = [p.master_path for p in photos] + [p.render_path or "" for p in photos]
    # a raw scan stays while any removed non-exported photo has no master crop on disk (never
    # destroy a raw scan before its master crops exist; an exported photo is already delivered)
    scan_ids = {p.scan_id for p in photos if p.scan_id}  # a disc photo has none
    for p in photos:
        if p.status != "exported" and not (p.master_path and (data / p.master_path).is_file()):
            scan_ids.discard(p.scan_id)
    crops = [c for p in photos for c in faces.drop_boxes(db, p.id)]  # unnamed samples go
    for p in photos:
        db.delete(p)
    db.execute(  # no photo keeps pointing at a duplicate original that is gone
        update(Photo)
        .where(Photo.duplicate_of.in_([p.id for p in photos]))
        .values(duplicate_of=None, duplicate_level=None, duplicate_reason=None)
    )
    db.flush()
    for scan in db.scalars(select(Scan).where(Scan.id.in_(scan_ids))):
        if not db.scalar(select(func.count()).select_from(Photo).where(Photo.scan_id == scan.id)):
            files.append(scan.path)
            if scan.path:
                files.append(str(preview_path(Path(scan.path), scan.id)))
            db.delete(scan)
    db.commit()
    for rel in files + crops:
        _unlink(data, rel)
    for p in photos:  # preview, dust mask and the rest of photos/<id>/
        _rmtree(data, f"photos/{p.id}")
        _rmtree(data, f"work/{p.id}")  # a video's: with the faces found so far
    return len(photos)


def settled(db: Session, photo_ids: list[str]) -> list[str]:
    """Of these photos, the ones with no export still waiting or failed (any target)."""
    open_ = select(Export.photo_id).where(Export.status != "done")
    return list(db.scalars(select(Photo.id).where(Photo.id.in_(photo_ids), Photo.id.not_in(open_))))


def after_export(db: Session, data: Path, photo_ids: list[str]) -> None:
    """`auto` policy: clean right after the target confirmed."""
    if setting(db, "cleanup_policy", "manual") == "auto":
        clear_photos(db, data, settled(db, photo_ids))


def run_cleanup(payload: dict[str, Any]) -> None:
    """Job handler. mode `exported`: the user's "Clear exported"; mode `policy`: the daily run."""
    settings = Settings.from_env()
    engine = make_engine(settings.data / "immascan.db")
    try:
        with Session(engine) as db:
            stmt = select(Photo.id).where(Photo.status == "exported")
            if payload.get("mode") == "policy":
                if setting(db, "cleanup_policy", "manual") != "after_days":
                    return
                days = setting(db, "cleanup_days", DEFAULT_DAYS)
                stmt = stmt.where(
                    Photo.exported_at < (datetime.now(UTC) - timedelta(days=days)).isoformat()
                )
            ids = list(db.scalars(stmt))
            for i in range(0, len(ids), 200):  # small transactions: the API shares this DB
                clear_photos(db, settings.data, settled(db, ids[i : i + 200]))
                jobs.report(payload, min(1.0, (i + 200) / len(ids)))
    finally:
        engine.dispose()


jobs.HANDLERS["cleanup"] = run_cleanup


def prune_versions() -> None:
    """Finished photos drop their earlier render versions after the set days (default 5)."""
    data = Settings.from_env().data
    engine = make_engine(data / "immascan.db")
    try:
        with Session(engine) as db:
            days = restore.version_days(db)
    finally:
        engine.dispose()
    restore.prune_versions(data, days)


async def daily() -> None:
    """The `after_days` run, the render version pruning and the sweep of old temporary files, at
    start and then every day; the sweep of old browser downloads at start and then every hour. In
    a thread of the API process (a quick DB + unlink pass; no job row, so an idle install shows
    nothing in the queue)."""
    from immascan_api import downloads  # it builds on the exports, which build on this module

    while True:
        try:
            await asyncio.to_thread(run_cleanup, {"mode": "policy"})
        except Exception:
            log.exception("daily cleanup failed")
        try:
            await asyncio.to_thread(prune_versions)
        except Exception:
            log.exception("render version pruning failed")
        await asyncio.to_thread(lowmem.sweep, Settings.from_env().data)
        for _ in range(DAILY_SECONDS // HOURLY_SECONDS):
            try:
                await asyncio.to_thread(downloads.sweep_all)
            except Exception:
                log.exception("download sweep failed")
            await asyncio.sleep(HOURLY_SECONDS)


router = APIRouter(
    prefix="/api/cleanup", tags=["cleanup"], dependencies=[Depends(auth.require_session)]
)


class CleanupOut(BaseModel):
    policy: Literal["auto", "manual", "after_days"]
    days: int
    exported: int  # photos "Clear exported" would remove now
    scans: int  # raw scans that go with them


class CleanupPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policy: Literal["auto", "manual", "after_days"] | None = None
    days: int | None = Field(default=None, ge=1, le=3650)


def state(db: Session) -> CleanupOut:
    ids = settled(db, list(db.scalars(select(Photo.id).where(Photo.status == "exported"))))
    gone = set(ids)
    scans = 0
    cut = select(Photo.scan_id).where(Photo.id.in_(ids), Photo.scan_id.is_not(None))
    for scan_id in set(db.scalars(cut)):
        if gone.issuperset(db.scalars(select(Photo.id).where(Photo.scan_id == scan_id))):
            scans += 1
    return CleanupOut(
        policy=setting(db, "cleanup_policy", "manual"),
        days=setting(db, "cleanup_days", DEFAULT_DAYS),
        exported=len(ids),
        scans=scans,
    )


@router.get("")
def get_cleanup(db: Db) -> CleanupOut:
    return state(db)


@router.patch("")
def patch_cleanup(body: CleanupPatch, db: Db) -> CleanupOut:
    for key, value in (("cleanup_policy", body.policy), ("cleanup_days", body.days)):
        if value is not None:
            db.merge(Setting(key=key, value=value))
    db.commit()
    return state(db)


@router.post("", status_code=202)
def clear_exported(db: Db) -> dict[str, str]:
    job = Job(kind="cleanup", payload={"mode": "exported"})
    db.add(job)
    db.commit()
    return {"job_id": job.id}
