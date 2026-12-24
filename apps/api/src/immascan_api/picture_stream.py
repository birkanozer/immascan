"""Finds what a camcorder wrote into the picture stream itself (m37): its date and place are in the
pictures of AVCHD and DV, in whatever container these are now."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

from immascan_api.metadata import MetadataError
from immascan_api.models import Video

CHUNK = 4 << 20
PIECES = 8  # of a DV file, where every picture has the date
DV_FRAME = re.compile(rb"\x1f\x07\x00[\x3f\xbf]")
# exiftool's H264.pm: an SEI message with this UUID and name has the camcorder's data
UUID = bytes.fromhex("17ee8c60f84d11d98cd60800200c9a66")
MARK = UUID + b"MDPM"
HALF = 10  # a packet border leaves one half of the mark whole
# its entries whose value tells one message from the next: the date without its time, the GPS
# position and date. The rest changes with every picture.
TELLING = {0x18, *range(0xB1, 0xB9), 0xCA}
MESSAGES = 100  # different ones that are read


def pieces(src: Path, video: Video) -> Iterator[tuple[str, bytes]]:
    """Small files for exiftool, as (ending, content), with all that a camcorder may have written
    into the pictures of `src`. MetadataError: there may be more, and nobody can tell."""
    with src.open("rb") as f:
        if video.video_codec == "dvvideo":
            yield from _dv(f, src.stat().st_size)
        elif video.video_codec == "h264":
            yield from _h264(f, ts=video.container == "mpegts")


def _dv(f: BinaryIO, size: int) -> Iterator[tuple[str, bytes]]:
    """shortcut: one picture each of some places from the start to the end, so a recording that is
    dated in a few places only may pass; read all of it if such discs turn up."""
    found = False
    last = max(0, size - CHUNK)
    for at in sorted({last * n // (PIECES - 1) for n in range(PIECES)}):
        f.seek(at)
        raw = f.read(CHUNK)
        if frame := DV_FRAME.search(raw):
            found = True
            yield ".dv", raw[frame.start() :][:144_000]
    if not found:
        raise MetadataError("no DV picture")


def _h264(f: BinaryIO, *, ts: bool) -> Iterator[tuple[str, bytes]]:
    """Reads all of it, for some cameras write the place only once they know it."""
    seen: set[tuple[bytes, ...]] = set()
    for at, back in _hits(f):
        after = (_in_packets if ts else _in_a_row)(f, at, back)
        if not after.startswith(MARK):
            if after.startswith(UUID):
                continue  # something else, e.g. captions
            raise MetadataError("half a mark")
        body = after.replace(b"\0\0\3", b"\0\0")  # H.264 puts the 3 there
        end = len(MARK) + 1 + 5 * int.from_bytes(body[len(MARK) :][:1])
        if len(body) < end or end == len(MARK) + 1:
            raise MetadataError("no whole message")
        entries = [body[n : n + 5] for n in range(len(MARK) + 1, end, 5)]
        key = bytes(e[0] for e in entries), *(e for e in entries if e[0] in TELLING)
        if key in seen:
            continue
        if len(seen) == MESSAGES:
            raise MetadataError("too many different messages")
        seen.add(key)
        yield ".mts", _as_ts(body[:end])


def _hits(f: BinaryIO) -> Iterator[tuple[int, int]]:
    """Where a half of the mark is, and how much of the mark comes before it."""
    at = 0
    while True:
        f.seek(at)
        if not (raw := f.read(CHUNK + HALF - 1)):
            return
        for half, back in ((MARK[:HALF], 0), (MARK[HALF:], HALF)):
            n = -1
            while (n := raw.find(half, n + 1)) >= 0:
                if not (back and raw.startswith(MARK, max(0, n - back))):  # not twice
                    yield at + n, back
        at += CHUNK


def _in_a_row(f: BinaryIO, at: int, back: int) -> bytes:
    f.seek(max(0, at - back))
    return f.read(2000)  # more than the longest message


def _in_packets(f: BinaryIO, at: int, back: int) -> bytes:
    """The same from a transport stream, without the headers and the packets of other streams."""
    begin = max(0, at - 32 * 204)
    f.seek(begin)
    raw = f.read(128 * 204)
    at -= begin
    for size in (188, 192, 204):  # plain, with a time code (AVCHD), with error correction
        for first in range(min(size, at + 1)):
            if len(syncs := raw[first::size]) > 4 and not syncs.strip(b"\x47"):
                break
        else:
            continue
        break
    else:
        raise MetadataError("no packets")
    own = at - (at - first) % size
    joined, cut = b"", 0
    for n in range(first, len(raw) - 187, size):
        packet = raw[n : n + 188]
        same = (packet[1] ^ raw[own + 1]) & 0x1F == 0 and packet[2] == raw[own + 2]
        if same and packet[3] & 0x10:
            body = packet[5 + packet[4] if packet[3] & 0x20 else 4 :]
            if n == own:
                cut = len(joined) + len(body) - (own + 188 - at)
            joined += body
    return joined[max(0, cut - back) :]


def _as_ts(body: bytes) -> bytes:
    """An SEI message alone in a transport stream, the only place where exiftool looks for it."""
    length = b"\xff" * (len(body) // 255) + bytes([len(body) % 255])
    nal = re.sub(rb"\0\0(?=[\0-\3])", b"\0\0\3", b"\6\5" + length + body + b"\x80")
    pes = bytes.fromhex("000001e00000800000 000001") + nal
    tables = (  # program 1 is in 0x100, its H.264 in 0x101; exiftool skips the checksums
        "47400010 00 00b00d0001c10000 0001e100 00000000",
        "47410010 00 02b0120001c10000 e101f000 1be101f000 00000000",
    )
    packets = [bytes.fromhex(t).ljust(188, b"\xff") for t in tables]
    for n in range(0, len(pes), 184):
        head = b"\x47\x01\x01\x10" if n else b"\x47\x41\x01\x10"
        packets.append(head + pes[n : n + 184].ljust(184, b"\0"))
    return b"".join(packets) + (b"\x47\x1f\xff\x10" + b"\xff" * 184) * 2
