"""Settings > Debug (m33): while `debug_orientation` is on, every border-text read (`ocr.photo_ocr`)
writes one `ocr_log` row: the time, every line read with its confidence and border side, the date
hint and what came of it, so the hints can be scored on real prints. The text read is photo
content (shown in the Debug help); no pixels, file names or paths. A row notes the date the user
then sets on the photo (by the hint or by hand, again on every later set), a dismissed hint, or
a hint left alone when the photo becomes ready or exported (where orientation rows settle);
rows settle with the switch off too and outlive their photo until cleared (one still pending
when its photo or its master went reads "deleted"). Writing a row never fails the read or the
edit."""

import csv
import io
import json
import logging
from collections import Counter
from typing import Any, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from immascan_api import orientation_debug
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db, now
from immascan_api.models import OcrLog, Photo

log = logging.getLogger(__name__)
OUTCOMES = (
    "pending", "applied", "corrected", "dismissed", "ignored", "no_text", "failed", "deleted",
)  # fmt: skip
# the export's columns: the row's own, then `data` (record), then the outcome
COLUMNS = [
    "id", "photo_id", "created_at", "version", "det_model", "rec_model", "ms", "error",
    "lines", "date_line", "confidence", "master_side", "date_from", "date_to", "precision",
    "outcome", "final_precision", "final_from", "final_to", "settled_at",
]  # fmt: skip


def record(s: Session, photo_id: str, outcome: str, data: dict[str, Any]) -> None:
    """One row for a read just done, in its own commit after the read's (the switch is read
    here). A failure is logged and costs the row only."""
    try:
        if orientation_debug.enabled(s):
            version = Settings.from_env().version
            s.add(OcrLog(photo_id=photo_id, outcome=outcome, data=data | {"version": version}))
            s.commit()
    except Exception as e:  # the class name only: the error text can hold the border text
        s.rollback()
        log.warning("ocr debug log: row not written (%s)", type(e).__name__)


def _applied(r: OcrLog) -> bool:
    d = r.data
    return (r.final_precision, r.final_from, r.final_to) == (
        d["precision"], d["date_from"], d["date_to"],
    )  # fmt: skip


Event = Literal["date", "dismissed", "done"]


def settle(db: Session, photos: list[Photo], event: Event) -> None:
    """The user's answer, after the edit's (or export's) commit, in its own, on each photo's
    newest row: `date` they set the date (applied when it is the hint, else corrected; again on
    every later set; a dismissed or dateless row only notes it), `dismissed` the hint, `done` the
    photo is ready or exported with the hint left alone (ignored). A failure is logged and costs
    the note only."""
    try:
        by_id = {p.id: p for p in photos if event != "done" or p.status in ("ready", "exported")}
        rows = db.scalars(select(OcrLog).where(OcrLog.photo_id.in_(by_id)).order_by(OcrLog.id))
        for r in {r.photo_id: r for r in rows}.values():  # ids are UUIDv7: the last is newest
            if event == "date":
                p = by_id[r.photo_id]
                r.final_precision, r.final_from, r.final_to = p.date_kind, p.date_from, p.date_to
                if r.outcome in ("pending", "applied", "corrected", "ignored"):
                    r.outcome = "applied" if _applied(r) else "corrected"
            elif r.outcome == "pending":
                r.outcome = "dismissed" if event == "dismissed" else "ignored"
            else:
                continue
            r.settled_at = now()
        db.commit()
    except Exception as e:  # the class name only: the error text can hold the border text
        db.rollback()
        log.warning("ocr debug log: answer not noted (%s)", type(e).__name__)


def recut(db: Session, photo_ids: list[str]) -> None:
    """After a cut's commit: a new master's read gets its own row, so the old master's rows
    still pending close as deleted (settled ones stay). A failure is logged only."""
    try:
        db.execute(
            update(OcrLog)
            .where(OcrLog.photo_id.in_(photo_ids), OcrLog.outcome == "pending")
            .values(outcome="deleted", settled_at=now())
        )
        db.commit()
    except Exception as e:
        db.rollback()
        log.warning("ocr debug log: old rows not closed (%s)", type(e).__name__)


def _outcome(r: OcrLog, alive: set[str]) -> str:
    if r.outcome == "pending" and r.photo_id not in alive:
        return "deleted"
    return r.outcome


def _rows(db: Session) -> list[dict[str, Any]]:
    """shortcut: built in memory (a row is ~0.5 KB: 10,000 photos ~5 MB), stream it if logs grow
    far past that."""
    alive = set(db.scalars(select(Photo.id).where(Photo.id.in_(select(OcrLog.photo_id)))))
    return [
        dict.fromkeys(COLUMNS)
        | r.data
        | {
            "id": r.id,
            "photo_id": r.photo_id,
            "created_at": r.created_at,
            "outcome": _outcome(r, alive),
            "final_precision": r.final_precision,
            "final_from": r.final_from,
            "final_to": r.final_to,
            "settled_at": r.settled_at,
        }
        for r in db.scalars(select(OcrLog).order_by(OcrLog.id))
    ]


router = APIRouter(
    prefix="/api/settings/ocr/debug", tags=["ocr"], dependencies=[Depends(require_session)]
)


class DebugOut(BaseModel):
    """Rows per outcome; the switch and Clear are the orientation log's (one Debug setting)."""

    rows: int
    pending: int
    applied: int
    corrected: int  # the user set another date
    dismissed: int
    ignored: int  # ready or exported with the hint left alone
    no_text: int  # no date found (the read text may still be there)
    failed: int
    deleted: int  # the photo went before the user decided


@router.get("")
def get_debug(db: Db) -> DebugOut:
    n = Counter(r["outcome"] for r in _rows(db))
    return DebugOut(rows=n.total(), **{o: n[o] for o in OUTCOMES})


def _file(body: str, kind: str, ext: str) -> Response:
    name = f"immascan-ocr-log.{ext}"
    return Response(
        body, media_type=kind, headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


def _cell(v: Any) -> Any:
    """Text read off a print is untrusted: a cell a spreadsheet would run as a formula gets a
    leading apostrophe (CSV only)."""
    return f"'{v}" if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


@router.get("/log.csv")
def log_csv(db: Db) -> Response:
    buf = io.StringIO()
    w = csv.DictWriter(buf, COLUMNS, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in _rows(db):
        r["lines"] = json.dumps(r["lines"], ensure_ascii=False)
        w.writerow({k: _cell(v) for k, v in r.items()})
    return _file(buf.getvalue(), "text/csv; charset=utf-8", "csv")


@router.get("/log.json")
def log_json(db: Db) -> Response:
    return _file(json.dumps(_rows(db), indent=1, ensure_ascii=False), "application/json", "json")
