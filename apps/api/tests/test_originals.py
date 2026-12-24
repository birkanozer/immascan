import errno
import os
import random
import signal
import struct
import subprocess
import sys
import time
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
import pyvips
from immascan_api import decode, imaging, lowmem, originals
from immascan_api import exiftool as exiftool_run
from immascan_api.decode import Unusable
from immascan_api.jobs import JobError
from immascan_api.originals import Decoder, Picture, Tags
from PIL import Image

W, H = 480, 300
TURNED = {5, 6, 7, 8}  # width and height swap
# where the stored picture must have its red corner so that it is top left once turned: the
# "visual top" and "visual left" of the EXIF standard's table, written down by hand
RED = {
    1: "top left", 2: "top right", 3: "bottom right", 4: "bottom left",
    5: "top left", 6: "bottom left", 7: "bottom right", 8: "top right",
}  # fmt: skip
SUFFIXES = {"jpeg": "jpg", "png": "png", "tiff": "tif"}


def picture(corner: str = "top left") -> np.ndarray[Any, Any]:
    """Grey steps with a red block in one corner, wider than high."""
    a = np.full((H, W, 3), 90, np.uint8)
    a[:, W // 2 :] = 140
    y = slice(0, 100) if "top" in corner else slice(H - 100, H)
    x = slice(0, 100) if "left" in corner else slice(W - 100, W)
    a[y, x] = (230, 20, 20)
    return a


def image(a: np.ndarray[Any, Any] | None = None) -> pyvips.Image:
    a = picture() if a is None else a
    return pyvips.Image.new_from_array(a).copy(interpretation="srgb")


def tagged(img: pyvips.Image, orientation: int) -> pyvips.Image:
    img = img.copy()
    img.set_type(pyvips.GValue.gint_type, "orientation", orientation)
    return img


def is_red(img: pyvips.Image, x: int, y: int) -> bool:
    r, g, b = img.getpoint(x, y)[:3]
    return r > 180 and g < 90 and b < 90


def assert_upright(img: pyvips.Image) -> None:
    """Red in the top left corner and in no other, three 8-bit bands, no turn left to do."""
    w, h = img.width, img.height
    corners = [is_red(img, x, y) for y in (4, h - 5) for x in (4, w - 5)]
    assert corners == [True, False, False, False]
    assert (img.bands, img.format, img.interpretation) == (3, "uchar", "srgb")
    left = [n for n in img.get_fields() if n == "orientation" or n.startswith("exif-")]
    assert left == []


def exiftool(path: Path, *args: str) -> None:
    subprocess.run(
        ["exiftool", "-q", "-overwrite_original", *args, str(path)], check=True, timeout=60
    )


def chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def lying(path: Path, w: int, h: int) -> Path:
    """The small file with another size in its header."""
    b = bytearray(path.read_bytes())
    if b.startswith(b"\x89PNG"):
        head = struct.pack(">II", w, h) + b[24:29]
        b[8:33] = chunk(b"IHDR", bytes(head))
    elif b.startswith(b"BM"):
        b[18:26] = struct.pack("<ii", w, h)
    elif b.startswith(b"GIF"):
        b[6:10] = struct.pack("<HH", w, h)
    else:
        at = max(b.find(b"\xff\xc0"), b.find(b"\xff\xc2"))
        b[at + 5 : at + 9] = struct.pack(">HH", h, w)
    path.write_bytes(b)
    return path


def tiff(path: Path, w: int, h: int, tags: dict[int, tuple[int, int, bytes]], data: bytes) -> Path:
    """A little-endian RGB TIFF. `tags`: type, count and value(s), besides the usual ones; `data`
    is every strip or tile."""
    n = -(-w // unpack(tags[322])) * -(-h // unpack(tags[323])) if 322 in tags else 0
    n = n or -(-h // unpack(tags[278]))
    start, length = (324, 325) if 322 in tags else (273, 279)
    tags = tags | {
        256: long(w), 257: long(h), 258: (3, 3, struct.pack("<3H", 8, 8, 8)),
        277: short(3), 284: short(1), length: (4, n, struct.pack("<I", len(data)) * n),
    }  # fmt: skip
    at = 8 + 2 + 12 * (len(tags) + 1) + 4
    first = at + sum(len(v) for _, _, v in tags.values() if len(v) > 4) + (4 * n if n > 1 else 0)
    tags[start] = (4, n, struct.pack("<I", first) * n)
    entries = extra = b""
    for tag, (kind, count, value) in sorted(tags.items()):
        if len(value) > 4:
            value, extra = struct.pack("<I", at + len(extra)), extra + value
        entries += struct.pack("<HHI", tag, kind, count) + value.ljust(4, b"\0")
    head = b"II*\0" + struct.pack("<IH", 8, len(tags))
    path.write_bytes(head + entries + bytes(4) + extra + data)
    return path


def long(value: int) -> tuple[int, int, bytes]:
    return 4, 1, struct.pack("<I", value)


def short(*values: int) -> tuple[int, int, bytes]:
    return 3, len(values), struct.pack(f"<{len(values)}H", *values)


def unpack(tag: tuple[int, int, bytes]) -> int:
    return int.from_bytes(tag[2], "little")


def test_sniff() -> None:
    heads = {
        b"\xff\xd8\xff\xe0": "jpeg", b"\x89PNG\r\n\x1a\n": "png", b"II*\0": "tiff",
        b"MM\0*": "tiff", b"BM\1\2": "bmp", b"GIF87a": "gif", b"GIF89a": "gif",
        b"GIF90a": None, b"II+\0": None, b"": None, b"\xff\xd8": None, b"%PDF-1.4": None,
    }  # fmt: skip
    assert {h: decode.sniff(h) for h in heads} == heads


# --- what gives a preview ---


def cmyk(p: Path) -> None:
    ink = 255 - image().bandjoin(255)  # no black ink
    ink.cast("uchar").copy(interpretation="cmyk").jpegsave(str(p))


def broken_profile(p: Path) -> None:
    img = image().copy()
    img.set_type(pyvips.GValue.blob_type, "icc-profile-data", b"no profile at all" * 20)
    img.jpegsave(str(p))


def multi_page(p: Path) -> None:
    both = image().join(image().invert(), "vertical")
    both.tiffsave(str(p), page_height=H, compression="lzw")


READABLE: dict[str, Callable[[Path], object]] = {
    "plain.jpg": lambda p: image().jpegsave(str(p)),
    "cmyk.jpg": cmyk,
    "progressive.jpg": lambda p: image().jpegsave(str(p), interlace=True),
    "broken-profile.jpg": broken_profile,
    "deep.png": lambda p: image().colourspace("rgb16").pngsave(str(p), bitdepth=16),
    "alpha.png": lambda p: image().bandjoin(255).pngsave(str(p)),
    "interlaced.png": lambda p: image().pngsave(str(p), interlace=True),
    "palette.png": lambda p: image().pngsave(str(p), palette=True),
    "pages.tif": multi_page,
    "tiles.tif": lambda p: image().tiffsave(str(p), tile=True, compression="deflate"),
    "jpeg.tif": lambda p: image().tiffsave(str(p), compression="jpeg"),
    "lab.tif": lambda p: image().colourspace("lab").tiffsave(str(p)),
    "float.tif": lambda p: image().colourspace("scrgb").tiffsave(str(p)),
}


@pytest.mark.parametrize("name", READABLE)
def test_preview(tmp_path: Path, name: str) -> None:
    src, dst = tmp_path / name, tmp_path / "preview.jpg"
    READABLE[name](src)
    before = src.read_bytes()
    kinds = {v: k for k, v in SUFFIXES.items()}
    assert decode.check(src) == kinds[name.rpartition(".")[2]]
    assert decode.make_preview(src, dst) == (W, H)
    out = pyvips.Image.new_from_file(str(dst))
    assert (out.width, out.height) == (W, H)
    assert_upright(out)
    assert src.read_bytes() == before


def test_preview_of_grey(tmp_path: Path) -> None:
    for n, img in enumerate((image()[0], image()[0].bandjoin(255))):
        img.copy(interpretation="b-w").pngsave(str(tmp_path / f"{n}.png"))
        decode.make_preview(tmp_path / f"{n}.png", tmp_path / "p.jpg")
        out = pyvips.Image.new_from_file(str(tmp_path / "p.jpg"))
        assert (out.bands, out.interpretation) == (3, "srgb")
        assert abs(out.getpoint(300, 200)[0] - 140) < 4


def test_preview_uses_the_profile(tmp_path: Path) -> None:
    """The same numbers mean stronger colours in Display P3 than in sRGB."""
    img = image(np.full((H, W, 3), (200, 80, 80), np.uint8))
    img.jpegsave(str(tmp_path / "srgb.jpg"), Q=95)
    p3 = img.icc_transform("p3", input_profile="srgb")
    p3.copy().jpegsave(str(tmp_path / "p3.jpg"), Q=95)
    assert abs(p3.getpoint(9, 9)[0] - 200) > 8  # stored with other numbers
    for name in ("srgb.jpg", "p3.jpg"):
        decode.make_preview(tmp_path / name, tmp_path / "p.jpg")
        shown = pyvips.Image.new_from_file(str(tmp_path / "p.jpg")).getpoint(9, 9)
        assert np.allclose(shown, (200, 80, 80), atol=4), name


@pytest.mark.parametrize("interlace", [False, True])
@pytest.mark.parametrize("damage", ["cut", "zeroed", "junk"])
def test_preview_of_a_damaged_jpeg(tmp_path: Path, damage: str, interlace: bool) -> None:
    src = tmp_path / "x.jpg"
    noise = np.random.default_rng(1).integers(0, 40, (H, W, 3), np.uint8)
    image(picture() // 2 + noise).jpegsave(str(src), interlace=interlace)
    b = src.read_bytes()
    n = len(b)
    middle = b[: n // 2] + bytes(4096) + b[n // 2 + 4096 :]
    src.write_bytes({"cut": b[: n // 2], "zeroed": middle, "junk": b + b"junk" * 999}[damage])
    assert decode.make_preview(src, tmp_path / "p.jpg") == (W, H)
    assert pyvips.Image.new_from_file(str(tmp_path / "p.jpg")).avg() > 0


def test_preview_size(tmp_path: Path) -> None:
    for name, w, h, want in (
        ("big.jpg", 4000, 2500, (1600, 1000)),
        ("big.png", 4000, 2500, (1600, 1000)),
        ("flat.png", 9000, 2, (1600, 1)),
        ("flat.jpg", 9000, 2, (1600, 1)),
        ("dot.png", 1, 1, (1, 1)),
    ):
        pyvips.Image.black(w, h, bands=3).copy(interpretation="srgb").write_to_file(
            str(tmp_path / name)
        )
        assert decode.make_preview(tmp_path / name, tmp_path / "p.jpg") == (w, h)
        out = pyvips.Image.new_from_file(str(tmp_path / "p.jpg"))
        assert (out.width, out.height) == want, name


def test_preview_has_no_tags(tmp_path: Path) -> None:
    src = tmp_path / "x.jpg"
    image().jpegsave(str(src))
    exiftool(src, "-Make=Canon", "-XMP-dc:Creator=somebody", "-Orientation#=6")
    decode.make_preview(src, tmp_path / "p.jpg")
    out = pyvips.Image.new_from_file(str(tmp_path / "p.jpg"))
    assert not [n for n in out.get_fields() if n.startswith("exif") or n.endswith("-data")]


# --- refused ---


@pytest.mark.parametrize(
    ("name", "w", "h"),
    [("i.jpg", 14000, 14000), ("i.png", 14000, 14000), ("b.jpg", 65000, 65000),
     ("b.png", 65000, 65000), ("b.bmp", 30000, 30000), ("b.bmp", 30000, -30000),
     ("b.gif", 30000, 30000)],
)  # fmt: skip
def test_too_large_is_never_decoded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, w: int, h: int
) -> None:
    src = tmp_path / name
    if name.endswith(("bmp", "gif")):
        Image.fromarray(picture()).save(src)
    else:
        image().write_to_file(str(src), interlace=name.startswith("i."))
    lying(src, w, h)

    def never(*a: Any, **kw: Any) -> None:
        raise AssertionError("decoded")

    monkeypatch.setattr(cv2, "imread", never)
    monkeypatch.setattr(decode, "upright", never)
    calls: list[Callable[[], object]] = [
        lambda: decode.check(src),
        lambda: decode.make_preview(src, tmp_path / "out"),
        lambda: decode.to_png(src, tmp_path / "out"),
    ]
    for call in calls:
        with pytest.raises(Unusable, match=r"^too_large$"):
            call()
    assert not (tmp_path / "out").exists()


def test_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def ok(w: int, h: int, **kw: Any) -> bool:
        src = tmp_path / "x.png"
        img = image().bandjoin(255) if kw.pop("alpha", False) else image()
        img = img.colourspace("rgb16") if (deep := kw.pop("deep", False)) else img
        img.pngsave(str(src), bitdepth=16 if deep else 8, **kw)
        try:
            return decode.check(lying(src, w, h)) == "png"
        except Unusable as e:
            assert str(e) == "too_large"
            return False

    # each is held whole once, as pixels, when the photo is rendered at full size
    assert ok(16_000, 8000) and not ok(16_000, 8001)
    assert ok(8000, 6000, alpha=True, deep=True) and not ok(8000, 6001, alpha=True, deep=True)
    assert ok(8000, 8000, interlace=True) and not ok(8000, 8001, interlace=True)
    # 8 bytes a pixel instead of 3
    assert ok(6000, 4000, interlace=True, alpha=True, deep=True)
    assert not ok(6000, 4001, interlace=True, alpha=True, deep=True)
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
    assert ok(6000, 4000) and not ok(6000, 4001)
    assert ok(6000, 4000, interlace=True) and not ok(6000, 4001, interlace=True)
    assert ok(3000, 3000, alpha=True, deep=True) and not ok(3000, 3001, alpha=True, deep=True)


def test_limits_of_a_progressive_jpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Held whole as what is stored of it, twice its pixels, before it is held as pixels."""
    src = tmp_path / "x.jpg"
    image().jpegsave(str(src), interlace=True)
    data = src.read_bytes()
    at = data.index(b"\xff\xc2") + 5  # the size in its frame header
    for low, w, h in (("0", 8000, 8000), ("1", 3200, 2500)):
        monkeypatch.setenv("IMMASCAN_LOW_MEMORY", low)
        for more in (0, 1):
            src.write_bytes(data[:at] + struct.pack(">HH", h + more, w) + data[at + 4 :])
            if more:
                with pytest.raises(Unusable, match=r"^too_large$"):
                    decode.check(src)
            else:
                assert decode.check(src) == "jpeg"


@pytest.mark.parametrize(("name", "lower"), [("x.bmp", 2400), ("x.gif", 1600)])
def test_limits_of_a_bitmap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, lower: int
) -> None:
    src = tmp_path / name
    Image.fromarray(picture()).save(src)
    for low, h in (("0", 5000), ("1", lower)):
        monkeypatch.setenv("IMMASCAN_LOW_MEMORY", low)
        assert decode.check(lying(src, 10_000, h)) == name[2:]
        with pytest.raises(Unusable, match=r"^too_large$"):
            decode.check(lying(src, 10_000, h + 1))


def test_bands(tmp_path: Path) -> None:
    """What is more than colour and alpha is dropped before anything is held."""
    src = tmp_path / "original-0123456789ab.tif"
    for bands in (5, 60):
        extra = pyvips.Image.black(H, W, bands=bands - 3) + 200
        img = image(picture(RED[6])).rot90().rot270()
        many = img.bandjoin(extra.cast("uchar").crop(0, 0, H, W).rot90())
        tagged(many.copy(interpretation="srgb"), 6).tiffsave(str(src))
        assert imaging.open_image(src).bands == bands
        assert decode.check(src) == "tiff"
        for long_side in (None, 200):
            assert_upright(imaging.open_master(src, long_side=long_side).copy_memory())


def test_limit_of_a_turned_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No less than one that is not turned; a progressive one is held twice."""
    src = tmp_path / "x.png"

    def ok(w: int, h: int, orientation: int, deep: bool = False, interlace: bool = False) -> bool:
        img = tagged(image().colourspace("rgb16") if deep else image(), orientation)
        img.pngsave(str(src), bitdepth=16 if deep else 8, interlace=interlace)
        try:
            return decode.check(lying(src, w, h)) == "png"
        except Unusable as e:
            assert str(e) == "too_large"
            return False

    assert ok(16_000, 8000, 6) and not ok(16_000, 8001, 6)
    assert ok(8000, 8000, 3, deep=True) and not ok(8000, 8001, 3, deep=True)
    assert ok(8000, 5333, 6, interlace=True) and not ok(8000, 5334, 6, interlace=True)
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
    assert ok(6000, 4000, 6) and not ok(6000, 4001, 6)  # a 24 MP camera held upright
    assert ok(6000, 4000, 6, interlace=True)


def test_content_decides_not_the_name(tmp_path: Path) -> None:
    image().tiffsave(str(tmp_path / "a.tif"))
    bmp = (tmp_path / "a.tif").rename(tmp_path / "a.bmp")
    assert decode.check(bmp) == "tiff"
    assert decode.make_preview(bmp, tmp_path / "p.jpg") == (W, H)
    with pytest.raises(Unusable, match="unreadable"):  # cv2 has a TIFF decoder too
        decode.to_png(bmp, tmp_path / "out.png")


@pytest.mark.parametrize(
    "data",
    [b"", b"B", b"just some text\n" * 50, b"BM", b"BM is how this text starts" * 9, b"GIF89a",
     b"\xff\xd8\xff", b"\xff\xd8\xff\xe0" + bytes(500), b"\x89PNG\r\n\x1a\n" + bytes(99),
     b"II*\0", b"II*\0\xff\xff\xff\xff", b"MM\0*" + bytes(500), b"%!PS-Adobe-3.0",
     b"GIF89a" + struct.pack("<HHBBB", 50, 50, 0, 0, 0) + b";"],
    ids=range(14),
)  # fmt: skip
def test_unreadable(tmp_path: Path, data: bytes) -> None:
    src = tmp_path / "x.jpg"
    src.write_bytes(data)
    for f in (decode.make_preview, decode.to_png):
        with pytest.raises(Unusable, match=r"^(unreadable|too_large)$"):
            f(src, tmp_path / "out")
    assert not (tmp_path / "out").exists()
    assert originals.read_tags([src]) == {src: Tags()}


def test_random_damage_is_unusable_or_works(tmp_path: Path) -> None:
    """Whatever is wrong inside, only Unusable comes out."""
    rng = random.Random(4)
    pil = Image.fromarray(picture())
    for name in ("x.gif", "x.bmp"):
        pil.convert("P").save(tmp_path / name)
    for name in ("x.jpg", "x.png", "x.tif"):
        image().write_to_file(str(tmp_path / name))
    for src in sorted(tmp_path.glob("x.*")):
        whole = src.read_bytes()
        for _ in range(40):
            b = bytearray(whole)
            for _ in range(rng.choice((1, 4, 20))):
                b[rng.randrange(min(len(b), 400))] = rng.randrange(256)
            src.write_bytes(b)
            try:
                if decode.check(src) in ("bmp", "gif"):
                    decode.to_png(src, tmp_path / "out")
                else:
                    decode.make_preview(src, tmp_path / "out")
            except Unusable as e:
                assert str(e) in ("unreadable", "too_large", "animated")


# --- BMP and GIF ---


def test_animated_gif(tmp_path: Path) -> None:
    src = tmp_path / "x.gif"
    frames = [Image.fromarray(picture(c)) for c in ("top left", "top right")]
    frames[0].save(src, save_all=True, append_images=frames[1:], loop=0, comment=b"two" * 200)
    with pytest.raises(Unusable, match=r"^animated$"):
        decode.check(src)


@pytest.mark.parametrize("name", ["palette.bmp", "colour.bmp", "bit.bmp", "still.gif"])
def test_to_png_keeps_the_pixels(tmp_path: Path, name: str) -> None:
    rgb = Image.fromarray(picture())
    img = {"palette": rgb.quantize(64), "colour": rgb, "bit": rgb.convert("1")}
    src, dst = tmp_path / name, tmp_path / "out.part"
    img.get(name.partition(".")[0], rgb.quantize(200)).save(src)
    decode.to_png(src, dst)
    want = np.asarray(Image.open(src).convert("RGB"))
    assert decode.check(dst) == "png"
    assert np.array_equal(np.asarray(Image.open(dst).convert("RGB")), want)
    assert decode.make_preview(dst, tmp_path / "p.jpg") == (W, H)


def test_to_png_transparency(tmp_path: Path) -> None:
    """A GIF keeps its transparent colour, shown white; a BMP's empty fourth byte is no alpha."""
    gif, bmp, dst = tmp_path / "x.gif", tmp_path / "x.bmp", tmp_path / "out.png"
    p = Image.fromarray(picture()).quantize(8)
    p.save(gif, transparency=p.getpixel((0, 0)))
    decode.to_png(gif, dst)
    alpha = np.asarray(Image.open(dst))[..., 3]
    assert alpha[5, 5] == 0 and alpha[-5, -5] == 255
    decode.make_preview(dst, tmp_path / "p.jpg")
    out = pyvips.Image.new_from_file(str(tmp_path / "p.jpg"))
    assert min(out.getpoint(5, 5)) > 245 and max(out.getpoint(400, 200)) < 160
    Image.fromarray(np.dstack([picture(), np.zeros((H, W), np.uint8)]), "RGBA").save(bmp)
    decode.to_png(bmp, dst)
    assert np.array_equal(np.asarray(Image.open(dst)), picture())


def test_a_full_disk_is_not_a_bad_file(tmp_path: Path) -> None:
    Image.fromarray(picture()).save(tmp_path / "x.bmp")
    image().jpegsave(str(tmp_path / "x.jpg"))
    full = Path("/dev/full")
    with pytest.raises(OSError):
        decode.to_png(tmp_path / "x.bmp", full)
    with pytest.raises(OSError):
        decode.make_preview(tmp_path / "x.jpg", full)


# --- the child that decodes first ---


@pytest.fixture
def child(tmp_path: Path) -> Iterator[Decoder]:
    decoder = Decoder(tmp_path)
    yield decoder
    decoder.stop()


def shot(child: Decoder, src: Path, waiting: Callable[[], None] = lambda: None) -> Picture:
    return child.picture(src, src.parent / "made.png", src.parent / "preview.jpg", waiting)


def pid(child: Decoder) -> int:
    assert child.proc is not None
    return child.proc.pid


def good(child: Decoder, tmp_path: Path) -> None:
    """The next file is not harmed by what the one before it did."""
    (tmp_path / "preview.jpg").unlink(missing_ok=True)
    image().jpegsave(str(tmp_path / "good.jpg"))
    assert shot(child, tmp_path / "good.jpg") == Picture("jpeg", W, H, 1)
    assert_upright(pyvips.Image.new_from_file(str(tmp_path / "preview.jpg")))


def refused(child: Decoder, src: Path, why: str) -> None:
    with pytest.raises(Unusable, match=f"^{why}$"):
        shot(child, src)
    good(child, src.parent)


def test_a_system_that_lets_nothing_be_set_in_proc(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As some sandboxes and old kernels. Every photo would be `unreadable`, for good."""
    python = tmp_path / "python"
    python.write_text(
        f"#!{sys.executable} -P\n"
        "import pathlib, runpy, sys\n"
        "write = pathlib.Path.write_text\n"
        "def write_text(self, *a, **kw):\n"
        "    if self.is_relative_to('/proc'):\n"
        "        raise PermissionError(13, 'refused')\n"
        "    return write(self, *a, **kw)\n"
        "pathlib.Path.write_text = write_text\n"
        "sys.argv = sys.argv[3:]\n"  # -P -m immascan_api.decode
        "runpy.run_module('immascan_api.decode', run_name='__main__', alter_sys=True)\n"
    )
    python.chmod(0o700)
    monkeypatch.setattr(originals.sys, "executable", str(python))
    good(child, tmp_path)


def test_one_child_decodes_every_kind(tmp_path: Path, child: Decoder) -> None:
    good(child, tmp_path)
    first = pid(child)
    tagged(image(picture(RED[6])), 6).tiffsave(str(tmp_path / "6.tif"))
    assert shot(child, tmp_path / "6.tif") == Picture("tiff", W, H, 6)
    Image.fromarray(picture()).save(tmp_path / "x.bmp")
    assert shot(child, tmp_path / "x.bmp") == Picture("bmp", W, H, 1)
    assert np.array_equal(np.asarray(Image.open(tmp_path / "made.png")), picture())
    (tmp_path / "text.jpg").write_bytes(b"no picture")
    refused(child, tmp_path / "text.jpg", "unreadable")
    assert pid(child) == first
    child.stop()
    assert not Path(f"/proc/{first}").exists()


def test_the_child_knows_no_secret(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMMASCAN_X_TOKEN", "hunter2")
    with (tmp_path / "immascan.db").open("w") as f:
        os.set_inheritable(f.fileno(), True)
        (tmp_path / "json.py").write_text("raise SystemExit")  # a name in the work folder
        good(child, tmp_path)
        proc = Path(f"/proc/{pid(child)}")
        assert b"hunter2" not in (proc / "environ").read_bytes()
        assert {os.readlink(fd) for fd in (proc / "fd").iterdir()}.isdisjoint({f.name})


INSIDE = {
    "many strips": ({278: long(16)}, "unreadable"),  # libtiff sees that the strips do not fit
    "one strip": ({278: long(65500)}, "too_large"),
    "one tile": ({322: long(2048), 323: long(2048)}, "unreadable"),
}


@pytest.mark.parametrize("low", ["0", "1"])
@pytest.mark.parametrize("name", INSIDE)
def test_a_file_that_is_larger_inside(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch, name: str, low: str
) -> None:
    """Every strip or tile is a progressive JPEG of 2048 x 65500, 800 MB when it is decoded. No
    header of the TIFF says so, and libtiff shows black where a JPEG got no memory."""
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", low)
    image().jpegsave(str(tmp_path / "x.jpg"), interlace=True, subsample_mode="off")
    data = lying(tmp_path / "x.jpg", 2048, 65500).read_bytes()
    layout, why = INSIDE[name]
    tags = {259: short(7), 262: short(6), 530: short(1, 1)} | layout
    src = tiff(tmp_path / "x.tif", 2048, 2048, tags, data)
    assert decode.check(src) == "tiff"
    good(child, tmp_path)
    with pytest.raises(Unusable, match=rf"^{why}$"):
        shot(child, src)
    if child.proc is not None:
        peak = Path(f"/proc/{pid(child)}/status").read_text().partition("VmHWM:")[2].split()[0]
        assert int(peak) >> 10 < (260 if low == "1" else 680)
    good(child, tmp_path)


@pytest.mark.parametrize(
    ("low", "own", "want"),
    [("0", None, "0"), ("0", "3", "3"), ("1", None, "1"), ("1", "2", "2")],  # 0: libvips decides
)
def test_the_child_reads_with_as_many_threads_as_the_app(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch,
    low: str, own: str | None, want: str,
) -> None:  # fmt: skip
    """Else its verdict says nothing about the app (`docker/entrypoint.sh` sets the 1)."""
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", low)
    monkeypatch.delenv("VIPS_CONCURRENCY", raising=False)
    if own:
        monkeypatch.setenv("VIPS_CONCURRENCY", own)
    good(child, tmp_path)
    env = Path(f"/proc/{pid(child)}/environ").read_bytes().split(b"\0")
    assert f"VIPS_CONCURRENCY={want}".encode() in env


@pytest.mark.parametrize(
    ("kind", "side", "size"), [("jpeg", 2800, 11200), ("deflate", 2800, 11200)]
)
def test_tiles_that_are_decoded_side_by_side(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch, kind: str, side: int, size: int
) -> None:
    """Every thread holds a tile, a progressive JPEG also its coefficients. What passes needs no
    more in the app, on a machine with many cores too."""
    monkeypatch.setenv("VIPS_CONCURRENCY", "16")
    if kind == "jpeg":
        black = pyvips.Image.black(side, side, bands=3).copy(interpretation="srgb")
        data = black.jpegsave_buffer(interlace=True, subsample_mode="off", keep="none")
        tags = {259: short(7), 262: short(6), 530: short(1, 1)}
    else:
        data, tags = zlib.compress(bytes(side * side * 3), 1), {259: short(8), 262: short(2)}
    tags |= {322: long(side), 323: long(side)}
    src = tiff(tmp_path / "original-x.tif", size, size, tags, data)
    try:
        shot(child, src)
    except Unusable as e:
        assert str(e) == "too_large"
    else:
        assert later(src, reads='("random",),') < decode.ROOM >> 20


def test_a_file_that_never_ends(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch
) -> None:
    good(child, tmp_path)
    os.mkfifo(tmp_path / "hang.jpg")  # opening it waits for ever
    monkeypatch.setattr(originals, "POLL_SECONDS", 0.05)
    with monkeypatch.context() as m:
        m.setattr(originals, "DECODE_SECONDS", 0.3)
        with pytest.raises(Unusable, match=r"^too_large$"):
            shot(child, tmp_path / "hang.jpg")
    assert child.proc is None
    good(child, tmp_path)

    class Stop(Exception):
        pass

    def stop() -> None:
        raise Stop

    old = pid(child)
    with pytest.raises(Stop):
        shot(child, tmp_path / "hang.jpg", stop)
    child.stop()
    assert not Path(f"/proc/{old}").exists()


def test_a_child_killed_from_outside(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(originals, "POLL_SECONDS", 0.05)
    good(child, tmp_path)
    os.kill(pid(child), signal.SIGKILL)  # between two files
    good(child, tmp_path)
    hang, killed = tmp_path / "hang.jpg", []
    os.mkfifo(hang)

    def kill_once() -> None:
        if not killed:
            killed.append(pid(child))
            hang.unlink()
            image().jpegsave(str(hang))
            os.kill(killed[0], signal.SIGKILL)

    assert shot(child, hang, kill_once).width == W  # the second try
    assert killed and pid(child) != killed[0]
    hang.unlink()
    os.mkfifo(hang)
    start = child._start
    monkeypatch.setattr(child, "_start", lambda _: start(lambda: None))  # not while it starts
    with pytest.raises(originals.Killed):  # no verdict on the file
        shot(child, hang, lambda: os.kill(pid(child), signal.SIGKILL))
    good(child, tmp_path)


def test_the_child_ends_with_its_parent(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "hang.jpg")
    code = """
import os, sys
from pathlib import Path
from immascan_api import originals
child, src = originals.Decoder(Path(sys.argv[1])), Path(sys.argv[1], "hang.jpg")
def die():
    print(child.proc.pid, flush=True)
    os._exit(9)
child._start(lambda: None)
child.picture(src, src, src, die)
"""
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE, check=False
    )
    assert done.returncode == 9
    left = Path(f"/proc/{int(done.stdout)}")
    for _ in range(50):
        if not left.exists() or "(zombie)" in (left / "status").read_text():
            return
        time.sleep(0.1)
    raise AssertionError("it lives on")


def test_a_child_that_cannot_start_blames_no_file(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "executable", "/bin/false")
    image().jpegsave(str(tmp_path / "x.jpg"))
    with pytest.raises(JobError, match="worker_crashed"):
        shot(child, tmp_path / "x.jpg")


def test_a_full_disk_in_the_child(tmp_path: Path, child: Decoder) -> None:
    Image.fromarray(picture()).save(tmp_path / "x.bmp")
    image().jpegsave(str(tmp_path / "x.jpg"))
    full = Path("/dev/full")
    for args in ((tmp_path / "x.bmp", full, tmp_path / "p"), (tmp_path / "x.jpg", full, full)):
        with pytest.raises(OSError) as e:
            child.picture(*args)
        assert e.value.errno == errno.ENOSPC
    good(child, tmp_path)


def test_answers_that_are_none(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child may be in the hands of the file."""
    fine = {"format": "jpeg", "width": 5, "height": 5, "orientation": 1}
    for answer in ([], {}, fine | {"format": "exe"}, fine | {"width": "5"}, fine | {"width": 0},
                   fine | {"height": 1 << 40}, fine | {"orientation": 9}, {"error": "x" * 99},
                   {"error": 5}):  # fmt: skip
        with monkeypatch.context() as m:
            m.setattr(child, "_ask", lambda *a, answer=answer: answer or {})
            with pytest.raises(Unusable, match=r"^unreadable$"):
                shot(child, tmp_path / "x.jpg")


JUNK = random.Random(1).randbytes(2048)


def damaged(b: bytes, sector: bytes = bytes(2048)) -> bytes:
    """A sector in the middle that could not be read, or was read wrong."""
    at = len(b) // 2
    return b[:at] + sector + b[at + 2048 :]


def noisy() -> pyvips.Image:
    noise = np.random.default_rng(1).integers(0, 40, (H, W, 3), np.uint8)
    return image(picture() // 2 + noise)


@pytest.mark.parametrize("compression", ["lzw", "deflate", "packbits", "ccittfax4", "jpeg"])
def test_a_damaged_tiff_is_shown(tmp_path: Path, child: Decoder, compression: str) -> None:
    src = tmp_path / "x.tif"
    fax = compression == "ccittfax4"
    img = (noisy()[1] > 80).copy(interpretation="b-w") if fax else noisy()
    img.tiffsave(str(src), compression=compression, bitdepth=1 if fax else 0)
    junk = () if compression == "jpeg" else (JUNK,)
    src.write_bytes(damaged(src.read_bytes(), *junk))
    if compression in ("lzw", "ccittfax4"):  # the others notice nothing or only warn
        with pytest.raises(pyvips.Error) as e:
            decode.open_image(src, fail_on="error").avg()
        assert decode._damaged(e.value)
    assert shot(child, src) == Picture("tiff", W, H, 1)
    assert pyvips.Image.new_from_file(str(tmp_path / "preview.jpg")).avg() > 0


def test_a_large_damaged_tiff_in_low_memory(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its pixels are held once, not for both passes."""
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
    src = tmp_path / "x.tif"
    noisy().resize(10, vscale=16, kernel="nearest").tiffsave(str(src), compression="lzw")
    src.write_bytes(damaged(src.read_bytes(), JUNK))
    with pytest.raises(pyvips.Error):
        decode.open_image(src, fail_on="error").avg()
    found = shot(child, src)
    assert found.width * found.height > 20_000_000


def test_a_tiff_that_ends_early_is_shown(tmp_path: Path, child: Decoder) -> None:
    strip = zlib.compress(random.Random(1).randbytes(W * 100 * 3))
    tags = {259: short(8), 262: short(2), 278: long(100)}
    src = tiff(tmp_path / "x.tif", W, H, tags, strip)
    src.write_bytes(src.read_bytes()[: -len(strip) // 2])
    with pytest.raises(pyvips.Error) as e:
        decode.open_image(src, fail_on="error").avg()
    assert decode._damaged(e.value)
    assert shot(child, src) == Picture("tiff", W, H, 1)


@pytest.mark.parametrize("interlace", [False, True])
def test_a_damaged_jpeg_is_shown(tmp_path: Path, child: Decoder, interlace: bool) -> None:
    src = tmp_path / "x.jpg"
    noisy().jpegsave(str(src), interlace=interlace)
    src.write_bytes(damaged(src.read_bytes()))
    assert shot(child, src) == Picture("jpeg", W, H, 1)
    assert pyvips.Image.new_from_file(str(tmp_path / "preview.jpg")).avg() > 0


def test_only_known_damage_is_damage() -> None:
    first, known = "unable to call avg\n", "  tiff2vips: Using code not yet in table\n"
    after = "tiff2vips: read error\ntiffload: load error\n"
    assert decode._damaged(Exception(first + known + after))
    for text in (
        "No space for data buffer at scanline 4294967295",
        "No space for strip buffer",
        "No space for LZW code table",
        "Failed to allocate memory for strip offsets (9 elements of 8 bytes each)",
        "Out of memory allocating 4000 byte temp buffer.",
        "Decoding error at scanline 0, insufficient memory",
        "Insufficient memory (case 4)",
        "JPEG strip/tile size exceeds expected dimensions, expected 9x16, got 9x65500",
        "something new",
    ):
        for lines in (f"tiff2vips: {text}\n", known + f"tiff2vips: {text}\n"):
            assert not decode._damaged(Exception(first + lines)), text
    for nothing in (
        "",
        first,
        first + after,
        first + "vips_tracked: out of memory -- size == 0MB\n",
    ):
        assert not decode._damaged(Exception(nothing))


def small_room(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mb: int, more: str = "") -> None:
    """The children started from now on have this much."""
    code = f"import sys; from immascan_api import decode as d; d.ROOM = {mb} << 20\n{more}"
    script = tmp_path / "python.sh"
    script.write_text(
        f"#!/bin/sh\nshift 3\nexec {sys.executable} -c '{code}\nd._serve(int(sys.argv[1]))' $1\n"
    )
    script.chmod(0o700)
    monkeypatch.setattr(sys, "executable", str(script))


def strips(path: Path, *parts: bytes) -> Path:
    """2000 pixels wide, 1000 rows for each part."""
    n = len(parts)
    tags = {259: short(8), 262: short(2), 278: long(1000)}
    src = tiff(path, 2000, 1000 * n, tags, b"".join(parts))
    b, head = bytearray(src.read_bytes()), src.stat().st_size - sum(map(len, parts))
    if n == 2:  # the helper gives all strips the same place and length
        same = struct.pack("<2I", head, head), struct.pack("<2I", *[sum(map(len, parts))] * 2)
        at = struct.pack("<2I", head, head + len(parts[0])), struct.pack("<2I", *map(len, parts))
        for a, new in zip(same, at, strict=True):
            b[b.index(a) : b.index(a) + 8] = new
    src.write_bytes(b)
    return src


def test_a_strip_that_gets_no_memory(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """libtiff goes on without it, and the picture has a black part."""
    raw = random.Random(1).randbytes(6_000_000)
    whole = zlib.compress(raw, 1).ljust(40_000_000, b"x")  # as long as libtiff will take it
    lost = damaged(zlib.compress(raw[:99] * 60_000, 1), JUNK)
    one = strips(tmp_path / "one.tif", whole)
    two = strips(tmp_path / "two.tif", lost, whole)  # damaged first, so it gets a second chance
    for src in (one, two):
        assert seen(child, src) > 90
    child.stop()
    refused = 0
    for mb in (50, 60, 70):  # enough for the pixels, not for the strip as well
        monkeypatch.setenv("VIPS_CONCURRENCY", "1")  # the same each time
        small_room(monkeypatch, tmp_path, mb)
        for src in (one, two):
            try:
                assert seen(child, src) > 90
            except Unusable:
                refused += 1
        child.stop()
        monkeypatch.undo()
    assert refused >= 3


def seen(child: Decoder, src: Path) -> float:
    """How bright the preview is."""
    shot(child, src)
    return float(pyvips.Image.new_from_file(str(src.parent / "preview.jpg")).avg())


def test_what_the_child_kept_is_no_room(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first file leaves 25 MB behind, and OpenCV with the 50 MB the limit goes up for it. The
    answer is what the child believes to have left, and what the kernel would give it."""
    fake = """
import resource
kept = []
def picture(*_):
    soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
    believed, given = d._full - d._status("VmRSS"), soft - d._status("VmData")
    kept.append(bytearray(75 << 20))
    resource.setrlimit(resource.RLIMIT_DATA, (hard, hard))
    return {"format": "jpeg", "width": believed >> 20, "height": given >> 20, "orientation": 1}
d.picture = picture
"""
    small_room(monkeypatch, tmp_path, 200, fake)
    image().jpegsave(str(tmp_path / "any.jpg"))
    first, second = (shot(child, tmp_path / "any.jpg") for _ in range(2))
    assert 195 <= first.width <= 201 and 195 <= first.height <= 201
    assert 170 <= second.width <= 176 and 170 <= second.height <= 176


@pytest.mark.parametrize("why", ["too_large", "unreadable"])
def test_a_used_child_has_not_the_last_word(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """What it kept of files before does not decide about this one. The header alone does."""
    fake = f"""
real, used = d.picture, []
def picture(*paths):
    used.append(1)
    if len(used) > 1:
        raise d.Unusable("{why}")
    return real(*paths)
d.picture = picture
"""
    small_room(monkeypatch, tmp_path, 200, fake)
    good(child, tmp_path)
    first = pid(child)
    image().pngsave(str(tmp_path / "wide.png"))
    with pytest.raises(Unusable, match=r"^too_large$"):
        shot(child, lying(tmp_path / "wide.png", 60_000, 60_000))
    assert pid(child) == first
    good(child, tmp_path)
    assert pid(child) != first


def claiming_profile(grid: int, inputs: int) -> bytes:
    """An ICC profile of 500 bytes with a table of grid ** inputs * 3 numbers, by its own word."""
    lut = b"mft2" + bytes(4) + bytes([inputs, 3, grid, 0])
    lut += struct.pack(">9i", 65536, 0, 0, 0, 65536, 0, 0, 0, 65536)
    lut += struct.pack(">HH", 2, 2) + struct.pack(">HH", 0, 65535) * inputs + bytes(64)
    white = struct.pack(">3i", 63190, 65536, 54061)
    tags = {b"A2B0": lut, b"wtpt": b"XYZ " + bytes(4) + white,
            b"desc": b"desc" + bytes(4) + struct.pack(">I", 5) + b"test".ljust(84, b"\0"),
            b"cprt": b"text" + bytes(4) + b"none".ljust(8, b"\0")}  # fmt: skip
    table, body, at = struct.pack(">I", len(tags)), b"", 132 + 12 * len(tags)
    for name, data in tags.items():
        table += name + struct.pack(">II", at + len(body), len(data))
        body += data.ljust(-(-len(data) // 4) * 4, b"\0")
    colours = b"RGB " if inputs == 3 else b"CMYK"
    head = b"lcms" + bytes([4, 0x30, 0, 0]) + b"mntr" + colours + b"Lab "
    head += struct.pack(">6H", 2020, 1, 1, 0, 0, 0) + b"acsp" + bytes(28) + white + bytes(48)
    return struct.pack(">I", at + len(body)) + head + table + body


LATER = """
import sys
from pathlib import Path
from immascan_api import decode, imaging
import pyvips
pyvips.Image.black(64, 64).copy(interpretation="srgb").jpegsave_buffer()
base = decode._status("VmHWM")
for src in sys.argv[1:]:
    for args in (READS):
        imaging.open_master(Path(src), *args).jpegsave_buffer()
print(decode._status("VmHWM") - base >> 20)
"""


def later(
    *passed: Path, env: dict[str, str] | None = None,
    reads: str = '(), ("random",), ("random", 1920)',
) -> int:  # fmt: skip
    """MB that the app needs for these files, one after the other."""
    done = subprocess.run(
        [sys.executable, "-c", LATER.replace("READS", reads), *map(str, passed)],
        env=os.environ | (env or {}), stdout=subprocess.PIPE, check=True,
    )  # fmt: skip
    return int(done.stdout)


def test_what_passed_is_harmless_later(
    tmp_path: Path, child: Decoder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside the child nothing is limited, so there no file may need more than it had inside."""
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", "1")
    cmyk(tmp_path / "ink.jpg")
    ink, rgb = pyvips.Image.new_from_file(str(tmp_path / "ink.jpg")), image()
    for name, img, profile in (
        ("profile3.jpg", rgb, claiming_profile(255, 3)),  # 95 MB
        ("profile4.jpg", ink, claiming_profile(80, 4)),  # 234 MB
        ("profile4.tif", ink, claiming_profile(80, 4)),
        ("p3.jpg", rgb.icc_transform("p3", input_profile="srgb"), None),
    ):
        img = img.copy()
        if profile:
            img.set_type(pyvips.GValue.blob_type, "icc-profile-data", profile)
        img.write_to_file(str(tmp_path / f"original-{name}"))
    big = pyvips.Image.black(6000, 4000, bands=3).copy(interpretation="srgb")
    third = big.crop(0, 0, 3200, 2500)  # the most a progressive JPEG may have
    third.jpegsave(str(tmp_path / "original-large.jpg"), interlace=True, subsample_mode="off")
    big.pngsave(str(tmp_path / "original-large.png"), interlace=True)
    noisy().tiffsave(str(tmp_path / "original-lost.tif"), compression="lzw")
    lost = tmp_path / "original-lost.tif"
    lost.write_bytes(damaged(lost.read_bytes()))
    passed = sorted(tmp_path.glob("original-*"))
    assert len(passed) == 7
    for src in passed:
        shot(child, src)
    # the room, less the ends that the child keeps free
    assert later(*passed, env=lowmem.ENV) < decode.ROOM_LOWMEM >> 20


# --- orientation ---


@pytest.mark.parametrize("fmt", ["jpeg", "png", "tiff"])
@pytest.mark.parametrize("orientation", range(1, 9))
def test_open_master_turns_by_exif(tmp_path: Path, fmt: str, orientation: int) -> None:
    path = tmp_path / f"original-0123456789ab.{SUFFIXES[fmt]}"
    big = image(picture(RED[orientation])).resize(4, kernel="nearest")
    tagged(big, orientation).write_to_file(str(path))
    w, h = (4 * H, 4 * W) if orientation in TURNED else (4 * W, 4 * H)
    for kw in ({}, {"access": "random"}):
        whole = imaging.open_master(path, **kw)
        assert (whole.width, whole.height) == (w, h)
        assert_upright(whole.copy_memory())
        for long_side in (900, 1920, 5000):
            small = imaging.open_master(path, long_side=long_side, **kw)
            k = {900: 2}.get(long_side, 1)
            assert (small.width, small.height) == (w // k, h // k)
            assert_upright(small.copy_memory())
    # not only a stream: regions can be read in any order
    img = imaging.open_master(path, access="random", long_side=900)
    assert not is_red(img.crop(0, img.height - 9, 9, 9), 4, 4)
    assert is_red(img.crop(0, 0, 9, 9), 4, 4)
    dst = tmp_path / "p.jpg"
    assert decode.make_preview(path, dst) == (4 * W, 4 * H)  # as stored
    assert_upright(pyvips.Image.new_from_file(str(dst)))


def test_orientation_as_a_camera_writes_it(tmp_path: Path) -> None:
    path = tmp_path / "original-0123456789ab.jpg"
    image(picture(RED[6])).jpegsave(str(path))
    exiftool(path, "-Orientation#=6", "-Make=Canon")
    assert_upright(imaging.open_master(path).copy_memory())
    exiftool(path, "-Orientation#=9")  # no such turn
    assert imaging.open_master(path).width == W


def test_open_master_leaves_scans_alone(tmp_path: Path) -> None:
    path = tmp_path / "master.tif"
    deep = tagged(image().colourspace("rgb16"), 6)
    deep.tiffsave(str(path))
    img = imaging.open_master(path, long_side=100)
    assert (img.width, img.height, img.format) == (W, H, "ushort")


def test_open_master_of_no_image(tmp_path: Path) -> None:
    path = tmp_path / "original-0123456789ab.jpg"
    path.write_bytes(b"text")
    with pytest.raises(JobError, match="unsupported_image"):
        imaging.open_master(path)


# --- tags ---


def test_read_tags(tmp_path: Path) -> None:
    def photo(name: str, *args: str) -> Path:
        path = tmp_path / name
        image().write_to_file(str(path))
        if args:
            exiftool(path, *args)
        return path

    place = ("-GPSLatitude=41.5", "-GPSLatitudeRef=S", "-GPSLongitude=29", "-GPSLongitudeRef=W")
    canon = ("-Make=Canon", "-Model=Canon PowerShot A70", "-DateTimeOriginal=2004:08:14 15:22:31")
    full = photo("full ü.jpg", *canon, *place, "-Orientation#=6", "-CreateDate=2010:01:01 10:00:00")
    zero = photo("zero.jpg", "-GPSLatitude=0", "-GPSLatitudeRef=N", "-GPSLongitude=0",
                 "-GPSLongitudeRef=E", "-Model=0300")  # fmt: skip
    no_ref = photo("no-ref.jpg", "-GPSLatitude=41.5", "-GPSLongitude=29", "-Make=EASTMAN KODAK",
                   "-Model=KODAK DC240")  # fmt: skip
    made = photo("made.png", "-Make=Sony", "-Model=DSC-P1", "-DateTimeOriginal=1999:12:31 23:59:59")
    edited = photo("edited.tif", "-CreateDate=2010:01:01 10:00:00")
    bare, gone = photo("bare.jpg"), tmp_path / "gone.jpg"
    assert originals.read_tags([full, zero, no_ref, made, edited, bare, gone]) == {
        full: Tags("2004-08-14T15:22:31", "Canon PowerShot A70", -41.5, -29.0),
        zero: Tags(camera="0300"),
        no_ref: Tags(camera="KODAK DC240"),
        made: Tags(taken_at="1999-12-31T23:59:59", camera="Sony DSC-P1"),
        edited: Tags(),  # when it was digitised or edited is not when it was taken
        bare: Tags(),
        gone: Tags(),
    }
    assert originals.read_tags([]) == {}


def test_dates_that_are_none() -> None:
    for text in (None, "", "0000:00:00 00:00:00", "    :  :     :  :  ", "2004:02:31 10:00:00",
                 "2004:08:14", "2004:08:14 25:00:00", "yesterday", 12, ["2004"]):  # fmt: skip
        assert originals._taken(text) is None, text
    assert originals._taken("2004:08:14 15:22:31.50+02:00") == "2004-08-14T15:22:31"


def test_places_that_are_none() -> None:
    for lat, lon in ((None, "3"), ("undef", "3"), ("inf", "3"), ("nan", "3"), ("91", "3"),
                     ("3", "181"), ("", ""), ("0", "0.0"), ([1], 2)):  # fmt: skip
        assert originals._place(lat, lon) == (None, None), (lat, lon)


def app1(data: bytes) -> bytes:
    return b"\xff\xe1" + struct.pack(">H", len(data) + 2) + data


def test_tags_of_hostile_files(tmp_path: Path) -> None:
    good = tmp_path / "good.jpg"
    image().jpegsave(str(good))
    plain = good.read_bytes()
    exiftool(good, "-DateTimeOriginal=2004:08:14 15:22:31", "-Make=Canon")
    tagged_file = good.read_bytes()
    want = Tags(taken_at="2004-08-14T15:22:31", camera="Canon")
    comment = b"\xff\xfe" + struct.pack(">H", 65002) + b"spam " * 13000

    def maker(note: bytes) -> bytes:
        """A little-endian EXIF block with a date and this MakerNote."""
        date = b"2004:08:14 15:22:31\0"
        make = b"Canon\0"
        tiff_head = struct.pack("<2sHI", b"II", 42, 8)
        ifd0 = struct.pack("<H", 2) + struct.pack("<HHII", 271, 2, 6, 38)
        ifd0 += struct.pack("<HHII", 34665, 4, 1, 44) + bytes(4)
        exif = struct.pack("<H", 2) + struct.pack("<HHII", 36867, 2, 20, 74)
        exif += struct.pack("<HHII", 37500, 7, len(note), 94) + bytes(4)
        return b"Exif\0\0" + tiff_head + ifd0 + make + exif + date + note

    loop = b"Exif\0\0" + struct.pack("<2sHIH", b"II", 42, 8, 0) + struct.pack("<I", 8)
    files = {
        "comments.jpg": tagged_file[:2] + comment * 160 + tagged_file[2:],
        "zero-note.jpg": plain[:2] + app1(maker(bytes(3000))) + plain[2:],
        "wild-note.jpg": plain[:2] + app1(maker(b"\xff" * 3000)) + plain[2:],
        "loop.jpg": plain[:2] + app1(loop) + plain[2:],
        "short.jpg": plain[:2] + app1(b"Exif\0\0II") + plain[2:],
        "cut.jpg": tagged_file[:60],
        "names.jpg": plain[:2]
        + app1(maker(b"\0").replace(b"Canon", b"\xff\x1b\n\xc3("))
        + plain[2:],
    }
    paths = [good]
    for name, data in files.items():
        paths.append(tmp_path / name)
        paths[-1].write_bytes(data)
    found = originals.read_tags(paths)
    assert list(found) == paths
    assert len(files["comments.jpg"]) > 10_000_000
    for name in ("good.jpg", "comments.jpg", "zero-note.jpg", "wild-note.jpg"):
        assert found[tmp_path / name] == want, name
    assert found[tmp_path / "loop.jpg"] == found[tmp_path / "short.jpg"] == Tags()
    camera = found[tmp_path / "names.jpg"].camera
    assert camera is None or camera.isprintable()


def test_one_file_cannot_take_the_tags_of_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tag as large as its file: more output, or more memory, than exiftool is given."""
    good, bad = tmp_path / "good.jpg", tmp_path / "bad.tif"
    image().jpegsave(str(good))
    exiftool(good, "-DateTimeOriginal=2004:08:14 15:22:31")
    n = 4 << 20
    model = (2, n, b"A" * (n - 1) + b"\0")
    tiff(bad, 10, 10, {259: short(1), 262: short(2), 272: model, 278: long(10)}, bytes(300))
    want = {bad: Tags(), good: Tags(taken_at="2004-08-14T15:22:31")}
    assert originals.read_tags([bad, good]) == want
    monkeypatch.setattr(originals, "EXIFTOOL_OUTPUT", 64 << 20)
    monkeypatch.setattr(exiftool_run, "MEMORY", 32 << 20)
    assert originals.read_tags([bad, good])[good] == want[good]
    monkeypatch.setenv("PATH", "")  # no exiftool at all
    assert originals.read_tags([bad, good]) == {bad: Tags(), good: Tags()}


def test_doubtful() -> None:
    newest, now = "2005-03-01T12:00:00+00:00", "2026-12-23T08:00:00.123456+00:00"
    for taken in ("2000-01-01T00:00:12", "2004-01-01T09:00:00", "2000-01-17T10:00:00",
                  "1980-06-05T10:00:00", "1994-12-31T23:59:59", "2005-03-02T12:00:01",
                  "9999-12-31T23:59:59", "0001-01-02T00:00:00"):  # fmt: skip
        assert originals.doubtful(taken, newest, now), taken
    for taken in ("2004-08-14T15:22:31", "1995-01-02T00:00:00", "2000-02-01T00:00:00",
                  "2005-03-02T12:00:00"):  # fmt: skip
        assert not originals.doubtful(taken, newest, now), taken
    assert not originals.doubtful("2026-12-23T18:00:00", None, now)  # ahead of UTC
    assert originals.doubtful("2026-12-25T08:00:00", None, now)
    assert originals.doubtful("2026-12-25T08:00:00", "2107-01-01T00:00:00+00:00", now)


# --- completing a damaged copy ---


def test_completes(tmp_path: Path) -> None:
    whole = random.Random(2).randbytes(10_000)
    bad = [[0, 10], [990, 20], [2000, 0], [3000, 2500], [9990, 10]]
    holed = bytearray(whole)
    for start, n in bad:
        holed[start : start + n] = bytes(n)
    path = tmp_path / "partial"

    def ask(data: bytes, spans: list[list[int]], block: int) -> bool:
        path.write_bytes(data)
        pieces: Iterator[bytes] = (whole[i : i + block] for i in range(0, len(whole), block))
        return originals.completes(pieces, path, spans)

    for block in (1, 7, 1000, 10_000, 1 << 20):
        assert ask(holed, bad, block)
        assert ask(whole, [], block) and ask(whole, bad, block)
        assert not ask(holed, bad[:-1], block)
        assert not ask(holed[:-1], bad, block) and not ask(holed + b"\0", bad, block)
        for at in (10, 989, 1010, 2999, 5500, 9989):  # right beside a hole
            other = bytearray(holed)
            other[at] ^= 1
            assert not ask(other, bad, block), at
