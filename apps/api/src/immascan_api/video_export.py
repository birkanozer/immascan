"""What leaves ImmaScan of a video (m37): an MP4 or MOV with the same pictures and sound and every
tag inside, or the original with an XMP sidecar. The original goes out whenever something is in
doubt: it has everything, so sending it never loses anything. Only when it has a date, place or name
that the user took back does it wait for the user's word."""

import dataclasses
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from sqlalchemy.orm import Session

from immascan_api import disc_store, exiftool, lowmem, metadata, picture_stream, video_tools
from immascan_api.config import Settings
from immascan_api.discs import CHUNK_FREE
from immascan_api.models import Photo, Video
from immascan_api.transports import MIME, TransportError

log = logging.getLogger(__name__)
# where the machine may be to blame: said so once, and a retry sends the original
MAY_PASS = ("changed", "timeout", "no_memory")
# of an original whose own ending says nothing to other programs (Immich refuses them)
ENDINGS = {
    "mpeg": ".mpg", "mpegvideo": ".mpg", "mpegts": ".mts", "avi": ".avi", "asf": ".wmv",
    "matroska": ".mkv", "mov": ".mp4", "dv": ".dv",
}  # fmt: skip


# it has a date, place or name that the user took back: sent only after a yes
HELD = "video_keeps_data"


class Ready(NamedTuple):
    file: Path
    ending: str
    sidecar: Path | None


def prepare(
    db: Session,
    data: Path,
    photo: Photo,
    names: Sequence[str],
    work: Path,
    *,
    strip: bool,
    retry: bool,
    agreed: bool,
) -> Ready:
    """The files to send, made in the empty folder `work`. `names`: of the people in it. `strip`:
    without them and those that came with the file. `retry`: an earlier attempt failed. `agreed`:
    the user knows that the original has what was taken back (`video_keeps_data`)."""
    people, names = names, [] if strip else names
    video, original = photo.video, photo.original
    assert video and original and original.source_path
    src = data / original.source_path
    ending = src.suffix if src.suffix in MIME else ENDINGS[video.container]
    version = Settings.from_env().version
    if not agreed and _in_stream(src, video, photo, work):
        raise TransportError(HELD)
    if video.export_as != "original":
        try:
            if made := _tagged(data, photo, names, src, work, ending, version, strip):
                return Ready(made, made.suffix, None)
            reason = "its file takes no tags"
        except video_tools.VideoError as e:
            if e.code == "no_space":
                raise TransportError("disk_full") from e
            if e.code in MAY_PASS and not retry:
                raise TransportError("video_failed") from e
            if e.code not in MAY_PASS and video.container != "mov":  # the same next time
                video.export_as = "original"
                db.commit()
            reason = e.code
        except metadata.MetadataError as e:
            if not retry:
                raise
            reason = str(e)
        log.warning("video %s is sent as it is: %s", photo.id, reason)
    sidecar = work / "sidecar.xmp"
    metadata.write_sidecar(sidecar, photo, names, version=version)
    if metadata.takes_back(photo, strip=strip) and (
        (own := _read(src)) is None or metadata.holds_back(photo, own, people, strip=strip)
    ):
        for made in work.glob("remuxed.m??"):  # without any text, but it took no tags
            if (found := _read(made)) is not None and not metadata.came_through(found):
                return Ready(made, made.suffix, sidecar)
        if not agreed:
            raise TransportError(HELD)
    return Ready(src, ending, sidecar)


def _in_stream(src: Path, video: Video, photo: Photo, work: Path) -> bool:
    """Whether a camcorder's date or place that the user took back is inside the picture stream,
    where no remux loses it. Yes when nobody can tell."""
    dated = photo.date_kind != "none" or metadata.keeps_date(photo)
    # a place that the import did not find was never shown: the user cannot have removed it
    placed = metadata.keeps_place(photo) or not photo.original or photo.original.lat is None
    if dated and placed:
        return False
    piece = work / "piece"
    try:
        for ending, raw in picture_stream.pieces(src, video):
            piece = work / f"piece{ending}"
            piece.write_bytes(raw)
            found = metadata.read_piece(piece)
            if any(metadata.holds_back(photo, tags, [], strip=False) for tags in found):
                return True
    except metadata.MetadataError:
        return True
    finally:
        piece.unlink(missing_ok=True)
    return False


def _read(path: Path) -> metadata.Tags | None:
    """None when nobody can tell what is in it. With `-ee` also the tags at the end of an MKV."""
    try:
        return metadata.read_video(path, "-ee") or None
    except metadata.MetadataError:
        return None


def _tagged(
    data: Path,
    photo: Photo,
    names: Sequence[str],
    src: Path,
    work: Path,
    ending: str,
    version: str,
    strip: bool,
) -> Path | None:
    """The tagged MP4 or MOV; None when exiftool does not write into this one."""
    assert photo.video
    container, own, carry = photo.video.container, None, None
    size, again = src.stat().st_size, True
    if container == "mov":  # one already: its tags change in a copy, unless something has to go
        own = metadata.read_video(src)
        again = metadata.video_loses(photo, own, strip=strip)
        carry = src if again else None
    copy, before, bare = size, src, carry is not None
    if again:
        if lowmem.active():
            exiftool.rest()  # ffmpeg needs its memory
        probe = video_tools.probe(src, container)
        # not "mov": how to repack it, whatever it is in now
        plan = video_tools.plan(dataclasses.replace(probe, demuxer="" if carry else container))
        if plan.export_as == "original":
            raise video_tools.VideoError("unsure")
        seconds = (photo.video.duration_ms or 0) / 1000
        for sound, codec in zip(probe.audio, plan.audio, strict=True):
            if codec != "copy":  # up to four times as large; two channels, if the length is known
                grown = sound.rate * sound.bits / 8 * 2 * seconds
                copy += int(min(grown or 3 * size, 3 * size))
    if disc_store.free(data) < copy * (2 if again else 1) + size * 0.1 + CHUNK_FREE:
        raise TransportError("disk_full")
    if again:
        ending = f".{plan.export_as}"
        before = work / f"remuxed{ending}"
        bare = bare or metadata.takes_back(photo, strip=strip) or bool(photo.description)
        video_tools.remux(src, before, probe, plan, bare=bare)
    made = work / f"tagged{ending}"
    if not metadata.write_video(
        before, made, photo, names, own, version=version, carry=carry, strip=strip, bare=bare
    ):
        return None
    if lowmem.active():
        exiftool.rest()
    video_tools.same_packets(before, made)
    if again:
        before.unlink()
    return made
