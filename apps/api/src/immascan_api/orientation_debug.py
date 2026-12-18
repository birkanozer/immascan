"""Settings > Debug (m32): while `debug_orientation` is on, every orientation guess at the cut
writes one `orientation_log` row of numbers and ids (no pixels, no names), so the user can later
judge v1 against v2 on real scans. Both models score each photo then (the one in use decides), so
a cut takes about v2's benchmark time longer. A row settles when the user sets the photo's turn
(accepted when it is the guess, else corrected) or marks it ready or it is exported unturned
(accepted); rows settle with the switch off too, and outlive their photo, until cleared (one
deleted before it settled reads "deleted")."""

import csv
import io
import json
import logging
from pathlib import Path
from typing import Any

import pyvips
from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from immascan_api import imaging
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, now
from immascan_api.models import OcrLog, OrientationLog, Photo, Scan, Setting

log = logging.getLogger(__name__)
KEY = "debug_orientation"
MODEL_FILES = {
    "v1": (imaging.ORIENT_MODEL, imaging.ORIENT_MODEL_SHA256),
    "v2": (imaging.ORIENT_HEAD, imaging.ORIENT_HEAD_SHA256),
}
TURNS = (0, 90, 180, 270)
# the export's columns: the row's own, then `data` (record), then the outcome
COLUMNS = [
    "id", "photo_id", "scan_id", "created_at", "version", "model", "model_file", "model_sha256",
    "decided_by", "threshold", "rotation", "unsure",
    *(f"{m}_{t}" for m in ("v1", "v2") for t in TURNS), "v1_ms", "v2_ms", "v1_error", "v2_error",
    *(f"faces_{t}" for t in TURNS), *(f"face_score_{t}" for t in TURNS),
    "face_turn", "faces_unsure", "deskew_deg", "photo_w", "photo_h",
    "page_w", "page_h", "page_dpi", "scan_dpi", "bit_depth", "source",
    "outcome", "final_rotation", "settled_at",
]  # fmt: skip


def enabled(db: Session) -> bool:
    row = db.get(Setting, KEY)
    return bool(row and row.value is True)


def record(
    s: Session,
    photo: Photo,
    scan: Scan,
    page: pyvips.Image,
    model: str,
    decided_by: str,
    detail: dict[str, Any],
) -> None:
    """One row for a guess `imaging.orient` just made on `photo` (its `detail` filled)."""
    name, sha = MODEL_FILES[model]
    s.add(
        OrientationLog(
            photo_id=photo.id,
            scan_id=scan.id,
            rotation=photo.rotation,
            unsure=photo.orientation_unsure,
            data=detail
            | {
                "version": Settings.from_env().version,
                "model": model,
                "model_file": name,
                "model_sha256": sha,
                "decided_by": decided_by,
                "threshold": imaging.ORIENT_SURE,
                "deskew_deg": round(photo.rect["angle"], 3),
                "photo_w": round(photo.rect["w"]),  # the master's size (page px)
                "photo_h": round(photo.rect["h"]),
                "page_w": page.width,
                "page_h": page.height,
                "page_dpi": imaging.page_dpi(page, scan.dpi),
                "scan_dpi": scan.dpi,
                "bit_depth": scan.bit_depth,
                "source": scan.source,
            },
        )
    )


def settle(db: Session, photos: list[Photo], turned: bool = False) -> None:
    """The user's answer: `turned` (they set the turn) settles each photo's row as its turn now,
    again on every later turn; otherwise a ready or exported photo settles a pending row."""
    by_id = {p.id: p for p in photos if turned or p.status in ("ready", "exported")}
    stmt = select(OrientationLog).where(OrientationLog.photo_id.in_(by_id))
    for row in db.scalars(stmt if turned else stmt.where(OrientationLog.final_rotation.is_(None))):
        row.final_rotation, row.settled_at = by_id[row.photo_id].rotation, now()


def score_rest(s: Session, data: Path, photo_id: str) -> None:
    """After the cut's commit: the model `orient` did not run scores the photo's preview (no write
    lock held meanwhile, v2 may take seconds). A failure costs the scores, never the cut."""
    try:
        row = s.scalars(
            select(OrientationLog)
            .where(OrientationLog.photo_id == photo_id)
            .order_by(OrientationLog.id.desc())
            .limit(1)
        ).one()
        preview = pyvips.Image.new_from_file(str(data / "photos" / photo_id / "preview.jpg"))
        bgr = preview.numpy()[..., ::-1]
        row.data = imaging.score_rest(bgr, dict(row.data))
        s.commit()
    except Exception:
        s.rollback()
        log.warning("orientation debug log: no scores of the other model", exc_info=True)


def _outcome(row: OrientationLog, alive: set[str]) -> str:
    if row.final_rotation is None:
        return "pending" if row.photo_id in alive else "deleted"
    return "accepted" if row.final_rotation == row.rotation else "corrected"


router = APIRouter(
    prefix="/api/settings/orientation/debug",
    tags=["orientation"],
    dependencies=[Depends(require_session)],
)


class DebugIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class DebugOut(DebugIn):
    rows: int
    accepted: int
    deleted: int  # the photo went before the user decided
    corrected: int
    pending: int


def _out(db: Session) -> DebugOut:
    final, guess = OrientationLog.final_rotation, OrientationLog.rotation
    gone = OrientationLog.photo_id.not_in(select(Photo.id))
    rows, open_, accepted, deleted = db.execute(
        select(
            func.count(),
            func.count().filter(final.is_(None)),
            func.count().filter(final == guess),
            func.count().filter(final.is_(None), gone),
        ).select_from(OrientationLog)
    ).one()
    return DebugOut(
        enabled=enabled(db),
        rows=rows,
        accepted=accepted,
        corrected=rows - open_ - accepted,
        pending=open_ - deleted,
        deleted=deleted,
    )


@router.get("")
def get_debug(db: Db) -> DebugOut:
    return _out(db)


@router.put("")
def put_debug(body: DebugIn, db: Db) -> DebugOut:
    """Log the guesses of photos cut from now on; off keeps the rows already there."""
    db.merge(Setting(key=KEY, value=body.enabled))
    db.commit()
    return _out(db)


def _rows(db: Session) -> list[dict[str, Any]]:
    """shortcut: built in memory (a row is ~0.6 KB: 10,000 photos ~6 MB), stream it if logs grow
    far past that."""
    out = []
    alive = set(db.scalars(select(Photo.id).where(Photo.id.in_(select(OrientationLog.photo_id)))))
    for r in db.scalars(select(OrientationLog).order_by(OrientationLog.id)):
        out.append(
            dict.fromkeys(COLUMNS)
            | r.data
            | {
                "id": r.id,
                "photo_id": r.photo_id,
                "scan_id": r.scan_id,
                "created_at": r.created_at,
                "rotation": r.rotation,
                "unsure": r.unsure,
                "outcome": _outcome(r, alive),
                "final_rotation": r.final_rotation,
                "settled_at": r.settled_at,
            }
        )
    return out


def _file(body: str, kind: str, ext: str) -> Response:
    name = f"immascan-orientation-log.{ext}"
    return Response(
        body, media_type=kind, headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


@router.get("/log.csv")
def log_csv(db: Db) -> Response:
    buf = io.StringIO()
    w = csv.DictWriter(buf, COLUMNS, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    w.writerows(_rows(db))
    return _file(buf.getvalue(), "text/csv; charset=utf-8", "csv")


@router.get("/log.json")
def log_json(db: Db) -> Response:
    return _file(json.dumps(_rows(db), indent=1), "application/json", "json")


@router.delete("/log", status_code=204)
def clear_log(db: Db) -> None:
    """Clears the border-text log (`ocr_debug`) too: one Debug setting, one Clear."""
    db.execute(delete(OrientationLog))
    db.execute(delete(OcrLog))
    db.commit()
