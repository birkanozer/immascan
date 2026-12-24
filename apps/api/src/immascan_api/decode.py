"""Opening and decoding picture files. This module imports nothing heavy: as a program it is the
child process in which every file from a disc (m36) is decoded first (`originals.Decoder`).

Those files come from strangers. What a file is comes from its first bytes and its size in pixels
from its header; that sorts out most of what is too large, but no header says what a decoder will
hold (a TIFF strip can contain a JPEG many times its size). So the kernel limits the child's memory
and the parent its time, and what passed there may be decoded anywhere later:

- JPEG: the coefficients of a progressive file are held whole at any scale, so also in the child;
  every scan is read there too. The full size adds rows, not pictures.
- PNG: read whole in the child, by the same calls.
- TIFF: each thread holds a tile, whose size the file chooses. So the child reads it as the app does
  when it renders it at full size: in any order, with as many threads.
- Some libraries go on without what they got no memory for (libtiff leaves a strip black, lcms a
  profile out), and outside they would get it. So the child tells the limit apart from damage
  without trusting their words: an error of libtiff ends the file unless it is one of DAMAGED, and
  a file passes only when all that may have been refused in silence would still have fitted.
- BMP and GIF: only the PNG made from them in the child is opened again.
- Rendered at full size (colour, dust, an export of those) every photo is read in any order, so all
  its pixels are held, like a scan's (from the libvips threshold on in a temporary file, which may
  be memory too). `check` limits that by the header: the child does it with TIFFs only."""

import contextlib
import ctypes
import errno
import json
import math
import os
import re
import resource
import signal
import struct
import sys
from pathlib import Path
from typing import IO, Any, Literal

import pyvips

from immascan_api import lowmem

type Format = Literal["jpeg", "png", "tiff", "bmp", "gif"]

# Scans and imports are untrusted: only the JPEG, PNG and TIFF parsers may ever run (blocked
# before any parse, not refused after it), and the magic bytes are checked before libvips sniffs.
pyvips.operation_block_set("VipsForeignLoad", True)
for _loader in ("VipsForeignLoadJpeg", "VipsForeignLoadPng", "VipsForeignLoadTiff"):
    pyvips.operation_block_set(_loader, False)
# files are rewritten in place (re-cut masters); a long-lived process must not serve old pixels
pyvips.cache_set_max(0)
LOADERS = {"jpegload", "pngload", "tiffload"}
MAGIC = (  # classic TIFF only: BigTIFF is not on the allow-list
    (b"\xff\xd8\xff", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"II*\x00", ".tif"),
    (b"MM\x00*", ".tif"),
)
HEAD = 8  # longest magic
FORMATS: dict[str, Format] = {".jpg": "jpeg", ".png": "png", ".tif": "tiff"}
DISC_MAGIC: tuple[tuple[bytes, Format], ...] = (
    *((magic, FORMATS[suffix]) for magic, suffix in MAGIC),
    (b"BM", "bmp"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
)
PIXEL_LIMIT = 200_000_000  # imports only: a scan the user asked for is kept at any size
# Pixels of a file from a disc that is progressive or interlaced: it is held whole while it is
# decoded, others row by row. So is a BMP or GIF. The others may have twice as many (`check`).
# These are for 3 bytes a pixel: one with more (CMYK, 16 bit) may have fewer.
# In low memory they are what a render with colours and dust has room for on a board with 512 MB:
# the container has 290 MB in use then for a camera's 24 million pixels. A progressive JPEG with
# full colour counts half as much again there, so 8: its 12 took all of the 320, now and then too
# few (scripts/pi_bench.py --disc 200 --review --dust).
INTERLACED_LIMIT, INTERLACED_LIMIT_LOWMEM = 64_000_000, 12_000_000
BITMAP_LIMIT = 50_000_000
GIF_LIMIT_LOWMEM = 16_000_000  # OpenCV holds nine bytes a pixel, and calls a lack of memory no GIF
PHOTO_PREVIEW_LONG_SIDE = 1600
PREVIEW_Q = 82

# What the child may hold on top of what it has after a first small picture. Honest files at the
# limits above need up to 440 MB with 8 threads, 107 in low memory. A TIFF that is one progressive
# JPEG gets there earlier, at about 35 and 10 million pixels.
ROOM, ROOM_LOWMEM = 576 << 20, 160 << 20
OPENCV = 50 << 20  # what it reserves once a BMP or GIF needs it, and mostly never touches
NEAR = 16 << 20  # this close to its room a file counts as too large, whatever became of it
LIBTIFF = 50 << 20  # libvips lets libtiff allocate no more than this
THREAD = 4 << 20  # allocated by one of many threads when it was not at the peak that is seen
STACK = 2 << 20  # of a thread; libvips itself asks for no less


class Unusable(Exception):
    """A file that cannot be a photo here; the message is `unreadable`, `too_large` or
    `animated` (`disc_files.import_error`)."""


def open_image(path: Path, access: str = "sequential", **options: Any) -> pyvips.Image:
    """Open `path` lazily (header only) if it is a JPEG, PNG or TIFF, else Unusable `unreadable`.
    `access="random"` for region reads (cutting photos)."""
    try:
        with path.open("rb") as f:
            head = f.read(HEAD)
    except OSError as e:
        raise Unusable("unreadable") from e
    if not any(head.startswith(m) for m, _ in MAGIC):
        raise Unusable("unreadable")
    try:
        img = pyvips.Image.new_from_file(str(path), access=access, **options)
        loader = str(img.get("vips-loader"))
    except pyvips.Error as e:
        raise Unusable("unreadable") from e
    if loader.removesuffix("_source").removesuffix("_buffer") not in LOADERS:
        raise Unusable("unreadable")
    return img


def orientation(img: pyvips.Image) -> int:
    """Its EXIF orientation, 1-8; 1 when there is none or no such turn."""
    value = img.get("orientation") if img.get_typeof("orientation") else 1
    return value if value in range(1, 9) else 1


def _believable(profile: bytes) -> bool:
    """No table in the ICC profile claims to be larger than its tag: lcms makes room for what is
    claimed, up to 512 MB for a profile of 2 KB.
    shortcut: one with floating point tables (mpet, very rare) is not used, read their sizes too
    if photos with wrong colours turn up."""
    try:
        (n,) = struct.unpack_from(">I", profile, 128)
        for i in range(min(n, 100)):
            at, size = struct.unpack_from(">II", profile, 136 + 12 * i)
            tag = profile[at : at + size]
            kind, inputs, outputs = tag[:4], *tag[8:10].ljust(2, b"\0")
            if kind == b"mpet":
                return False
            if kind in (b"mft1", b"mft2"):
                claimed = tag[10] ** inputs * outputs * (1 if kind == b"mft1" else 2)
            elif kind in (b"mAB ", b"mBA ") and (clut := struct.unpack_from(">I", tag, 24)[0]):
                claimed = math.prod(tag[clut : clut + inputs]) * outputs * tag[clut + 16]
            else:
                continue
            if claimed > size:
                return False
    except struct.error, IndexError:
        return False
    return bool(n <= 100)  # lcms takes no more


def upright(
    path: Path, access: str = "sequential", long_side: int | None = None, whole: bool = False,
    **options: Any,
) -> pyvips.Image:  # fmt: skip
    """A file from a disc that passed the child: turned by its EXIF orientation (mirrored
    ones too), 8-bit sRGB by its ICC profile, three bands (transparent parts white), without any
    metadata. `long_side`: decoded at a fraction of its size, never below `long_side`; the caller
    does the exact resize. `whole`: a PNG or TIFF is still read as at full size and in any order,
    which takes the most memory. `options` go to the loader. Unusable when it is no picture;
    damaged pixels raise pyvips.Error, here or when they are read."""
    img = open_image(path, **options)
    if orientation(img) != 1:
        access = "random"  # libvips cannot turn a stream
    k = max(1, max(img.width, img.height) // long_side) if long_side else 1
    jpeg = str(img.get("vips-loader")).startswith("jpegload")
    if k > 1 and jpeg:
        k = max(n for n in (1, 2, 4, 8) if n <= min(k, img.width, img.height))
        img = pyvips.Image.new_from_file(str(path), access=access, shrink=k)
    elif k > 1:
        img = (open_image(path, "random", **options) if whole else img).shrink(k, k, ceil=True)
    elif access != "sequential":
        img = open_image(path, access, **options)
    colours = 4 if img.interpretation == "cmyk" else 3 if img.bands > 2 else 1
    if img.bands > colours + 1:  # more than an alpha channel
        img = img.extract_band(0, n=colours)
    if img.get_typeof("icc-profile-data"):
        bare = img.copy()  # `colourspace` would try the profile of a CMYK picture once more
        bare.remove("icc-profile-data")
        try:
            usable = _believable(img.get("icc-profile-data"))
            img = img.icc_transform("srgb", embedded=True, depth=8) if usable else bare
        except pyvips.Error:  # a broken profile: as if it had none
            img = bare
    img = img.colourspace("srgb").cast("uchar")
    if img.hasalpha():
        img = img.flatten(background=255)
    img = img.extract_band(0, n=3)
    if k > 1 and not jpeg and access == "random":  # the small copy is held, not the whole picture
        img = img.copy_memory()
    img = img.autorot()
    # its EXIF would otherwise travel into every file made from these pixels
    for name in img.get_fields():
        if name.endswith("-data") or name.startswith("exif-"):
            img.remove(name)
    return img


# --- files from a disc ---


def sniff(head: bytes) -> Format | None:
    return next((fmt for magic, fmt in DISC_MAGIC if head.startswith(magic)), None)


def _bmp_size(f: IO[bytes]) -> tuple[int, int]:
    (header,) = struct.unpack("<14xI", f.read(18))
    if header == 12:  # OS/2
        w, h = struct.unpack("<HH", f.read(4))
    else:
        w, h = struct.unpack("<ii", f.read(8))
    return w, abs(h)  # negative: stored top to bottom


def _gif_size(f: IO[bytes]) -> tuple[int, int]:
    """The size of a GIF with one picture (or none: cv2 refuses that); Unusable `animated`."""

    def skip_colours(flags: int) -> None:
        if flags & 0x80:
            f.seek(3 << (flags & 7) + 1, 1)

    w, h, flags = struct.unpack("<6xHHBxx", f.read(13))
    skip_colours(flags)
    frames = 0
    while (block := f.read(1)) in (b"\x2c", b"\x21"):  # a picture, an extension
        if block == b"\x2c":
            frames += 1
            if frames > 1:
                raise Unusable("animated")
            skip_colours(struct.unpack("<8xB", f.read(9))[0])
        f.read(1)  # LZW code size, or the kind of extension
        while (n := f.read(1)) not in (b"", b"\0"):
            f.seek(n[0], 1)
    return w, h


def check(path: Path) -> Format:
    """What the file is, from its header alone; nothing is decoded. Raises Unusable."""
    at_once = INTERLACED_LIMIT_LOWMEM if lowmem.active() else INTERLACED_LIMIT
    try:
        with path.open("rb") as f:
            fmt = sniff(f.read(HEAD))
            f.seek(0)
            if fmt == "bmp":
                (w, h), limit = _bmp_size(f), min(BITMAP_LIMIT, 2 * at_once)
            elif fmt == "gif":
                (w, h), limit = _gif_size(f), GIF_LIMIT_LOWMEM if lowmem.active() else BITMAP_LIMIT
            else:
                img = open_image(path)
                w, h, limit = img.width, img.height, 2 * at_once
                pixel = img.bands * {"uchar": 1, "ushort": 2}.get(img.format, 8)
                held = w * h if img.get_typeof("interlaced") else 0
                if fmt == "png" and lowmem.active():
                    held = 0  # interlaced or not, only its pixels are held (measured: the same)
                if fmt == "jpeg" and lowmem.active():
                    held *= 1.5
                if not held or orientation(img) != 1:  # as pixels: half of what decoding holds
                    held += w * h / 2
                if held * max(3, pixel) > at_once * 3:
                    raise Unusable("too_large")
    except struct.error as e:
        raise Unusable("unreadable") from e
    if fmt is None or w <= 0 or h <= 0:
        raise Unusable("unreadable")
    if w * h > limit:
        raise Unusable("too_large")
    return fmt


def _reason(e: Exception) -> str:
    """Only a word for the user: nothing depends on it."""
    no_memory = re.search(r"memory|no space for|allocate|creating thread", str(e), re.IGNORECASE)
    return "too_large" if no_memory else "unreadable"


def to_png(path: Path, dst: Path) -> None:
    """A BMP or GIF as a PNG with the same pixels. Raises Unusable; OSError when `dst` cannot be
    written. The BMP's fourth byte is no transparency, a GIF's transparent colour is kept."""
    fmt = check(path)
    if fmt not in ("bmp", "gif"):  # cv2 would pick any of its other decoders
        raise Unusable("unreadable")
    import cv2  # and with it numpy: only these two formats pay for it

    cv2.setNumThreads(1)
    try:
        bgr = cv2.imread(str(path), cv2.IMREAD_UNCHANGED if fmt == "gif" else cv2.IMREAD_COLOR)
    except cv2.error as e:
        raise Unusable(_reason(e)) from e
    if bgr is None:
        raise Unusable("unreadable")
    h, w, bands = bgr.shape
    img = pyvips.Image.new_from_memory(bgr.data, w, h, bands, "uchar")
    img = img[2].bandjoin([img[1], img[0], *([img[3]] if bands == 4 else [])])
    try:
        img.copy(interpretation="srgb").pngsave(str(dst))
    except pyvips.Error as e:
        for code in (errno.ENOSPC, errno.EDQUOT):
            if os.strerror(code) in str(e):
                raise OSError(code, "PNG not written") from e
        raise Unusable(_reason(e)) from e


# TIFF compressions whose decoder needs no memory that the file could ask for: none, fax, LZW,
# deflate, PackBits. The others (JPEG, LZMA, WebP, ...) have a size of their own inside.
PLAIN_TIFF = {1, 2, 3, 4, 5, 8, 32773, 32946}


def _plain(path: Path) -> bool:
    """A TIFF that names a compression, and only from PLAIN_TIFF, however often."""
    with path.open("rb") as f:
        order = "<" if f.read(4)[:2] == b"II" else ">"
        try:
            f.seek(*struct.unpack(f"{order}I", f.read(4)))
            (n,) = struct.unpack(f"{order}H", f.read(2))
            entries = [struct.unpack(f"{order}HHIHH", f.read(12)) for _ in range(n)]
        except struct.error:
            return False
    # as SHORT, the type the format prescribes: any other reads as something else here
    found = {value if (kind, count) == (3, 1) else 0 for tag, kind, count, value, _ in entries
             if tag == 259}  # fmt: skip
    return bool(found) and found <= PLAIN_TIFF


# What libtiff says of bytes that are lost or wrong (tif_read.c and those codecs, 4.7)
DAMAGED = tuple(
    re.compile("tiff2vips: " + text)
    for text in (
        r"Read error (at|on) .*; got \d+ bytes, expected \d+",
        r"Using code not yet in table",
        r"(LZWDecode: )?Corrupted LZW table at scanline \d+",
        r"Wrong length of decoded string: data probably corrupted at scanline \d+",
        r"LZWDecode: Strip \d+ not terminated with EOI code",
        r"Not enough data (at|for) scanline \d+( \(short \d+ bytes\))?",
        r"(LZW|ZIP)Decode: Scanline \d+ cannot be read due to previous error",
        r"Decoding error at scanline \d+(, (invalid|incorrect) [a-z/ ]+)?",
        r"(Bad code word|Uncompressed data \(not supported\)) at line \d+ of .*",
    )
)
AFTER = {"tiff2vips: read error", "tiffload: load error"}  # libvips, after any of its errors


def _damaged(e: Exception) -> bool:
    """Every cause named in the error says that the data is damaged, and there is one. The first
    line is pyvips' own."""
    lines = {x.strip() for x in str(e).strip().splitlines()[1:]} - AFTER
    return bool(lines) and all(any(d.fullmatch(x) for d in DAMAGED) for x in lines)


def make_preview(path: Path, dst: Path) -> tuple[int, int]:
    """Write the preview of a JPEG, PNG or TIFF (upright, sRGB, no tags) and return the file's
    width and height as stored, before its EXIF turn. Raises Unusable; OSError when `dst` cannot
    be written."""

    tiff = check(path) == "tiff"

    def decoded(**options: Any) -> tuple[pyvips.Image, bytes]:
        side = PHOTO_PREVIEW_LONG_SIDE
        img = upright(path, long_side=side, whole=tiff, **options)
        img = img.thumbnail_image(side, size="down")
        return open_image(path), img.jpegsave_buffer(Q=PREVIEW_Q, keep="none")

    strict = {"fail_on": "error"} if tiff else {}
    unseen = 0  # bytes that may have been refused without an error
    try:
        stored, data = decoded(**strict)
    except pyvips.Error as e:
        if not (strict and _damaged(e) and _plain(path)):
            raise Unusable(_reason(e)) from e
        # and what the threads get at the same time shows less in the peak
        unseen = LIBTIFF + (_threads() - 1) * THREAD
    if unseen:  # not in the handler: the error keeps the pixels of the first pass
        try:
            stored, data = decoded()
        except pyvips.Error as e:
            raise Unusable(_reason(e)) from e
    if stored.get_typeof("icc-profile-data"):
        unseen += 4 * len(stored.get("icc-profile-data"))  # as lcms holds it
    if _short_of(unseen):
        raise Unusable("too_large")
    dst.write_bytes(data)
    return stored.width, stored.height


# --- the child ---


def _threads() -> int:
    """Of libvips; its own rule."""
    return int(os.environ.get("VIPS_CONCURRENCY") or 0) or len(os.sched_getaffinity(0))


_full: int | None = None  # resident bytes that use up the room; None: no child, no limit


def _status(name: str) -> int:
    """Bytes from /proc/self/status."""
    text = Path("/proc/self/status").read_text()
    return int(text.partition(f"{name}:")[2].split()[0]) << 10


def _short_of(more: int) -> bool:
    """With this much more the file in hand would have come NEAR its limit at some time. Or one
    before it: then a new child, which has seen none, is asked again (`Decoder.picture`)."""
    return _full is not None and _status("VmHWM") + more + NEAR > _full


def picture(raw: Path, png: Path, preview: Path) -> dict[str, Any]:
    """Everything the import decodes of one file: the preview, and before it `png` from a BMP or
    GIF. Width, height and orientation are those of the picture that is kept."""
    global _full
    fmt = check(raw)
    if fmt in ("bmp", "gif"):
        soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
        resource.setrlimit(resource.RLIMIT_DATA, (hard, hard))  # and stays: OpenCV stays loaded
        if _full is not None:
            _full += hard - soft
        to_png(raw, png)
        raw = png
    w, h = make_preview(raw, preview)
    turn = orientation(open_image(raw))
    return {"format": fmt, "width": w, "height": h, "orientation": turn}


def _serve(parent: int) -> None:
    """A line of JSON in ([raw, png, preview]), one out; ends with its input."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C is for the parent
    ctypes.CDLL(None).prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG: also in the middle of a file
    if os.getppid() != parent:
        return
    with contextlib.suppress(OSError):  # rather this process than the app
        Path("/proc/self/oom_score_adj").write_text("1000")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # ending without memory is no bug to keep
    # The stacks of the libvips threads count, touched or not: small ones, also kept by glibc when
    # a thread ends (it keeps 40 MB). And the first threads before the limit is worked out.
    libc, attr = ctypes.CDLL(None), ctypes.create_string_buffer(64)  # pthread_attr_t
    libc.pthread_attr_init(attr)
    libc.pthread_attr_setstacksize(attr, ctypes.c_size_t(STACK))
    libc.pthread_setattr_default_np(attr)
    pyvips.Image.black(64, 64).copy(interpretation="srgb").jpegsave_buffer()
    global _full
    room = ROOM_LOWMEM if lowmem.active() else ROOM
    limit = _status("VmData") + room  # RLIMIT_DATA counts private writable memory, touched or not
    resource.setrlimit(resource.RLIMIT_DATA, (limit, limit + OPENCV))
    print("{}", flush=True)
    for line in sys.stdin:
        answer: dict[str, Any]
        started = False
        limit, _ = resource.getrlimit(resource.RLIMIT_DATA)
        _full = _status("VmRSS") + limit - _status("VmData")  # less what it kept of other files
        try:
            paths = [Path(p) for p in json.loads(line)]
            check(paths[0])
            started = True
            answer = picture(*paths)
        except Unusable as e:
            answer = {"error": "too_large" if _short_of(0) else str(e)}
        except MemoryError:
            answer = {"error": "too_large"}
        except OSError as e:
            answer = {"error": "too_large"} if e.errno == errno.ENOMEM else {"errno": e.errno}
        # not for its header: a child that keeps nothing of files before may have room for it
        answer["again"] = started and "error" in answer
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    _serve(int(sys.argv[1]))
