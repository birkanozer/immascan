"""Writes the discs of the e2e run (discs.spec.ts) as images for `fake_indexer.py`.

Usage: python make_discs.py DIR
"""

import io
import random
import sys
from pathlib import Path

from fake_indexer import write_disc
from PIL import Image

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)


def photo(n: int) -> bytes:
    """A camera's JPEG, another one for each `n`: taken in July 2009, every second with a place."""
    small = Image.frombytes("RGB", (8, 6), random.Random(n).randbytes(8 * 6 * 3))
    exif = Image.Exif()
    exif[0x10F], exif[0x110] = "Canon", "Canon PowerShot A70"
    exif.get_ifd(0x8769)[0x9003] = f"2009:07:{n % 28 + 1:02} 12:{n % 60:02}:00"
    if n % 2:
        exif.get_ifd(0x8825).update({1: "N", 2: (40.0, 10.0, 48.0), 3: "E", 4: (29.0, 3.0, 36.0)})
    file = io.BytesIO()
    small.resize((320, 240), Image.Resampling.BICUBIC).save(file, "JPEG", exif=exif)
    return file.getvalue()


def photos(first: int, count: int) -> list[tuple[str, bytes]]:
    return [(f"100PHOTO/IMG_{i + 1:04}.JPG", photo(first + i)) for i in range(count)]


def title(n: int) -> list[tuple[str, bytes]]:
    """A DVD title in two files, another one for each `n`, which goes into its first navigation
    packet, which no program reads for the picture."""
    vob = bytearray((Path(__file__).parent / "title.vob").read_bytes())
    vob[vob.index(b"\0\0\1\xbf") + 500] = n
    half = len(vob) // 4096 * 2048
    parts = bytes(vob[:half]), bytes(vob[half:])
    return [(f"VIDEO_TS/VTS_01_{i}.VOB", part) for i, part in enumerate(parts, 1)]


rest = [("Movies/Clip 1.AVI", random.Random(0).randbytes(20480)), ("notes.txt", b"Summer\n" * 99)]
write_disc(out / "HOLIDAY_2008.img", photos(0, 130) + rest, first=2030, sectors=4000)
# the import, once in each language: a disc, and another one with the same photos and a film
imports = ("SUMMER_2009", "SUMMER_COPY", 1000), ("YAZ_2009", "YAZ_KOPYA", 2000)
for n, (name, copy, first) in enumerate(imports, 1):
    write_disc(out / f"{name}.img", photos(first, 6), first=1)
    write_disc(out / f"{copy}.img", photos(first, 6)[::-1] + title(n), first=1)
