"""A camcorder's date and place inside the picture stream (m37), which no remux loses."""

import random
import re
from pathlib import Path

import pytest
from immascan_api import metadata, picture_stream, video_export, video_tools
from immascan_api.models import Photo, PhotoOriginal, Video
from test_video_scan import Clip

DATE = [bytes.fromhex("1802200408"), bytes.fromhex("1914152231")]
VOID = [bytes.fromhex(f"{t:02x}00000000") for t in range(0xB2, 0xB5)]
# 41 degrees north: 41/1, 0/1, 0/1 (its zeros need the escapes of H.264)
PLACE = [
    b"\xb1N\0\0\0",
    *(bytes([0xB2 + n]) + v.to_bytes(2) + b"\0\1" for n, v in enumerate((41, 0, 0))),
]
DATED = Photo(date_kind="none", original=PhotoOriginal(taken_at="2004-08-14", hint_open=False))
PLACED = Photo(
    date_kind="exact", date_from="2004-08-14", date_to="2004-08-14",
    original=PhotoOriginal(taken_at="2004-08-14", lat=41.0, lon=29.0, hint_open=False),
)  # fmt: skip


def sei(entries: list[bytes], mark: bytes = b"MDPM") -> bytes:
    body = bytes.fromhex("17ee8c60f84d11d98cd60800200c9a66") + mark
    body += bytes([len(entries)]) + b"".join(entries)
    body = b"\6\5" + bytes([len(body)]) + body + b"\x80"
    return b"\0\0\1" + re.sub(rb"\0\0(?=[\0-\3])", b"\0\0\3", body)


def ts(stream: bytes, size: int, first: int = 184) -> bytes:
    """`stream` in packets with a sound packet after each; the first one has `first` bytes of it."""
    out, at, take = b"", 0, first
    while at < len(stream):
        part = stream[at : at + take]
        gap = 184 - len(part)
        head = b"\x47\1\0" + (b"\x30" if gap else b"\x10")
        fill = bytes([gap - 1]) + (b"\0" + b"\xff" * (gap - 2) if gap > 1 else b"") if gap else b""
        for packet in (head + fill + part, b"\x47\1\1\x10" + b"\x55" * 184):
            out += (b"\0" * (size - 188) if size == 192 else b"") + packet
            out += b"\0" * 16 if size == 204 else b""
        at, take = at + take, 184
    return out


def there(tmp: Path, raw: bytes, container: str, photo: Photo = DATED, codec: str = "h264") -> bool:
    (work := tmp / "work").mkdir(exist_ok=True)
    (src := tmp / "film").write_bytes(raw)
    found = video_export._in_stream(src, Video(container=container, video_codec=codec), photo, work)
    assert not list(work.iterdir())
    return found


NOISE = random.Random(1).randbytes(3000)


@pytest.mark.parametrize("container", ["mov", "matroska", "avi", "asf"])
def test_in_any_container(tmp_path: Path, container: str) -> None:
    assert there(tmp_path, NOISE + sei(DATE) + NOISE, container)
    assert there(tmp_path, sei(DATE), container)
    assert not there(tmp_path, NOISE, container)


def test_a_real_remux(clip: Clip, tmp_path: Path) -> None:
    src, out = clip("camera.mts"), tmp_path / "out.mp4"
    probe = video_tools.probe(src, "mpegts")
    video_tools.remux(src, out, probe, video_tools.plan(probe))
    assert there(tmp_path, out.read_bytes(), "mov")


@pytest.mark.parametrize("size", [188, 192, 204])
def test_split_over_packets(tmp_path: Path, size: int) -> None:
    """Camcorders put it at the same place of each picture: a split one is split everywhere."""
    whole = sei(DATE)
    for first in (*range(3, len(whole), 4), 184):
        assert there(tmp_path, ts(whole + NOISE, size, first), "mpegts"), first
    assert there(tmp_path, ts(sei(PLACE) + NOISE, size, 40), "mpegts", PLACED)


def test_once_deep_inside(tmp_path: Path) -> None:
    """Also where two reads meet."""
    piece = picture_stream.CHUNK
    for at in (piece - 25, piece - 12, piece - 1, 2 * piece + 77):
        assert there(tmp_path, b"\x55" * at + sei(DATE) + b"\x55" * 5000, "mov"), at


def test_only_what_was_removed(tmp_path: Path) -> None:
    assert not there(tmp_path, sei(DATE) * 3, "mov", PLACED)
    assert there(tmp_path, sei(DATE) * 3 + sei(DATE + PLACE), "mov", PLACED)
    assert there(tmp_path, sei(DATE + VOID) * 3 + sei(DATE + PLACE), "mov", PLACED)
    assert not there(tmp_path, sei(DATE, mark=b"GA94"), "mov")  # captions
    never_shown = Photo(date_kind="none", lat=1.0, lon=1.0, original=PhotoOriginal(hint_open=False))
    assert not there(tmp_path, sei(DATE + PLACE), "mov", never_shown)
    kept = Photo(date_kind="exact", original=PhotoOriginal(hint_open=False))
    assert not there(tmp_path, sei(DATE), "mov", kept)


@pytest.mark.parametrize(
    "raw",
    [
        sei(DATE)[:-9],  # cut off
        sei([b"\x02\0\0\0\0"]),  # nothing that exiftool knows
        sei([]),
        sei(DATE)[4:18] + NOISE,
        b"".join(sei([bytes([0x18, 2, n // 256, n % 256, 8])]) for n in range(300)),
    ],
    ids=["short", "unknown", "empty", "half", "endless"],
)
def test_unreadable_counts_as_there(tmp_path: Path, raw: bytes) -> None:
    assert there(tmp_path, raw, "mov", PLACED)


def test_packets_that_cannot_be_told(tmp_path: Path) -> None:
    assert there(tmp_path, NOISE + sei(DATE) + NOISE, "mpegts", PLACED)


def test_dv_without_a_frame(clip: Clip, tmp_path: Path) -> None:
    assert there(tmp_path, NOISE, "avi", codec="dvvideo")
    assert there(tmp_path, b"", "avi", codec="dvvideo")
    assert there(tmp_path, clip("camera_dv.avi").read_bytes(), "avi", codec="dvvideo")


@pytest.mark.parametrize("raw", [b"", NOISE, b"\x47" + NOISE], ids=["empty", "noise", "one sync"])
def test_a_piece_that_exiftool_does_not_know(tmp_path: Path, raw: bytes) -> None:
    (piece := tmp_path / "piece.mts").write_bytes(raw)
    with pytest.raises(metadata.MetadataError):
        metadata.read_piece(piece)
