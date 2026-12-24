"""Videos inside the app (m37): what `PhotoOut` says about one, its file, its strip, and another
look through it. Everything else about a video is that of a photo, whose picture is its poster."""

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, StrictBool
from sqlalchemy.orm import Session, object_session
from starlette.exceptions import HTTPException

from immascan_api import disc_files, jobs, video_scan
from immascan_api.auth import require_session
from immascan_api.config import Settings
from immascan_api.db import Db
from immascan_api.models import Photo, PhotoOriginal, Video

router = APIRouter(prefix="/api/photos", tags=["videos"], dependencies=[Depends(require_session)])


class VideoOut(BaseModel):
    duration_ms: int | None  # null until it is looked through
    width: int  # with square pixels
    height: int
    container: str
    codec: str
    playable: bool  # by a browser
    strip: bool
    export_as: str  # mp4, mov or original
    subtitles: bool  # it has some, which are not exported
    scan: str  # waiting, running, done or failed (also when its job is)
    progress: float
    scan_error: str | None
    faces: bool  # they are (or were) looked for


def _playable(v: Video) -> bool:
    return (
        v.container == "mov" and v.video_codec == "h264" and set(v.audio_codecs) <= {"aac", "mp3"}
    )


def out(p: Photo) -> VideoOut | None:
    if (v := p.video) is None:
        return None
    # the strip is written before the duration
    known, done = v.duration_ms, v.scan == "done"
    db = object_session(p)
    gone = v.scan in ("waiting", "running") and db is not None and not video_scan.comes(db)
    return VideoOut(
        duration_ms=known, width=round(p.rect["w"]), height=round(p.rect["h"]),
        container=v.container, codec=v.video_codec, playable=_playable(v), strip=known is not None,
        export_as=v.export_as, subtitles=v.subtitles, scan="failed" if gone else v.scan,
        progress=1.0 if done else min(v.position_ms / known, 1.0) if known else 0.0,
        scan_error=v.scan_error, faces=v.scan_faces,
    )  # fmt: skip


def _get(db: Session, photo_id: str) -> tuple[Video, PhotoOriginal]:
    if (photo := db.get(Photo, photo_id)) is None:
        raise HTTPException(404, "photo_not_found")
    if photo.video is None or photo.original is None:
        raise HTTPException(404, "not_a_video")
    return photo.video, photo.original


@router.get("/{photo_id}/strip")
def get_strip(photo_id: str, db: Db) -> FileResponse:
    """Ten frames side by side."""
    _get(db, photo_id)
    path = Settings.from_env().data / "photos" / photo_id / "strip.jpg"
    if not path.is_file():
        raise HTTPException(404, "no_strip")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})


@router.get("/{photo_id}/video")
def get_video(photo_id: str, db: Db, download: bool = False) -> FileResponse:
    """The original, also in parts (Range). It is a stranger's file on our origin: a browser may
    only play it, as the one type we name, or save it."""
    video, original = _get(db, photo_id)
    path = Settings.from_env().data / (original.source_path or "")
    if not path.is_file():
        raise HTTPException(404, "file_not_found")
    plays = _playable(video) and not download
    return FileResponse(
        path,
        media_type="video/mp4" if plays else "application/octet-stream",
        filename=disc_files.entry_name(original.path).rpartition("/")[2],
        content_disposition_type="inline" if plays else "attachment",
        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
    )


class ScanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    faces: StrictBool


@router.post("/{photo_id}/video/scan", status_code=202)
def scan_video(photo_id: str, body: ScanIn, db: Db) -> jobs.JobOut:
    """Look through it (again), with or without faces."""
    video, _ = _get(db, photo_id)
    waits = video.scan in ("waiting", "running") and video.scan_faces == body.faces
    if waits and video_scan.is_open(db):  # else its job failed
        raise HTTPException(409, "video_busy")
    job = video_scan.look(db, photo_id, body.faces)
    db.commit()
    return jobs.JobOut.model_validate(job)
