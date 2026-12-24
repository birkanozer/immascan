"""End to end: split a synthetic page, edit a photo's metadata, export to a folder, read the
file back with exiftool. Then the files of disc photos (m36): `metadata.write_original`."""

import base64
import hashlib
import json
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import time
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import pyvips
from fastapi.testclient import TestClient
from immascan_api import exiftool, imaging, metadata, restore
from immascan_api.metadata import Face, MetadataError
from immascan_api.models import Photo, PhotoOriginal
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_export import folder_target, run
from test_split import THREE, add_scan, photos, run_job


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    r = tmp_path / "export-root"
    r.mkdir()
    monkeypatch.setenv("IMMASCAN_EXPORT_ROOT", str(r))
    return r


@pytest.mark.skipif(shutil.which("exiftool") is None, reason="exiftool not installed here")
def test_split_edit_export_writes_the_tags_into_an_upright_file(
    app_client: TestClient, data_dir: Path, root: Path
) -> None:
    scan_id = add_scan(app_client, data_dir, THREE)
    assert run_job(app_client, "scan_split", scan_id=scan_id)["status"] == "done"
    rows = photos(app_client, scan_id)
    pid, rect = rows[0].id, rows[0].rect

    r = app_client.patch(
        f"/api/photos/{pid}",
        json={
            "rotation": 90,
            "date": {"kind": "exact", "from": "1975-06-12", "to": "1975-06-12"},
            "place": {"name": "Bursa, Bursa, Türkiye", "lat": 40.18, "lon": 29.06},
            "description": "Piknik\nçay",
        },
    )
    assert r.status_code == 200, r.text
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        s.get_one(Photo, pid).status = "ready"

    run(app_client, data_dir, [pid], folder_target(app_client))
    [out] = (root / "inbox").glob("*.jpg")
    tags = json.loads(
        subprocess.run(
            ["exiftool", "-j", "-n", "-G1", "-charset", "exif=utf8", str(out)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout
    )[0]
    assert tags["ExifIFD:DateTimeOriginal"] == "1975:06:12 12:00:00"
    assert (tags["GPS:GPSLatitudeRef"], tags["GPS:GPSLongitudeRef"]) == ("N", "E")
    assert tags["GPS:GPSLatitude"] == pytest.approx(40.18)
    assert tags["XMP-dc:Description"] == "Piknik\nçay"
    assert tags["XMP-photoshop:City"] == "Bursa" and tags["XMP-photoshop:Country"] == "Türkiye"
    assert tags["XMP-xmp:CreatorTool"].startswith("ImmaScan v")
    assert tags["IPTC:Keywords"] == "ImmaScan"
    assert tags.get("IFD0:Orientation", 1) == 1  # the rotation is baked into the pixels
    img = pyvips.Image.new_from_file(str(out))
    assert (img.width, img.height) == (round(rect["h"]), round(rect["w"]))  # turned upright


@pytest.mark.skipif(shutil.which("exiftool") is None, reason="exiftool not installed here")
def test_lossless_export_and_a_tagged_master(
    app_client: TestClient, data_dir: Path, root: Path
) -> None:
    scan_id = add_scan(app_client, data_dir, THREE)
    assert run_job(app_client, "scan_split", scan_id=scan_id)["status"] == "done"
    pid = photos(app_client, scan_id)[0].id
    date = {"kind": "exact", "from": "1975-06-12", "to": "1975-06-12"}
    assert app_client.patch(f"/api/photos/{pid}", json={"rotation": 90, "date": date}).is_success
    engine: Engine = app_client.app.state.engine  # type: ignore[attr-defined]
    with Session(engine) as s, s.begin():
        photo = s.get_one(Photo, pid)
        photo.status = "ready"
        master = data_dir / photo.master_path
    before = hashlib.sha256(master.read_bytes()).hexdigest()

    run(app_client, data_dir, [pid], folder_target(app_client), format="tiff", include_master=True)
    [out] = (root / "inbox").glob("*_001.tif")
    [copy] = (root / "inbox").glob("*-master.tif")
    with Session(engine) as s:
        photo = s.get_one(Photo, pid)
        assert photo.status == "exported"
        want = restore.process(data_dir, photo).numpy()  # from the master, not the JPEG render
    assert (pyvips.Image.new_from_file(str(out)).numpy() == want).all()
    assert tags(out)["ExifIFD:DateTimeOriginal"] == "1975:06:12 12:00:00"
    got = tags(copy)
    assert got["ExifIFD:DateTimeOriginal"] == "1975:06:12 12:00:00"
    assert got["IFD0:Orientation"] == 6  # the master is not turned: viewers turn it
    assert hashlib.sha256(master.read_bytes()).hexdigest() == before  # the stored one untouched


def tags(path: Path) -> dict[str, object]:
    out = subprocess.run(
        ["exiftool", "-j", "-n", "-G1", str(path)], capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout)[0]  # type: ignore[no-any-return]


# --- the files of disc photos (m36) --------------------------------------------------------

needs_exiftool = pytest.mark.skipif(
    shutil.which("exiftool") is None, reason="exiftool not installed here"
)
OLD_DAY = (b"2004:08:14", b"2004-08-14", b"20040814")
RED, GREEN = (250, 10, 10), (10, 240, 10)


def picture(orientation: int = 1) -> pyvips.Image:
    """120 x 80 when shown upright: red corner top left, a green "face"; stored so that a viewer
    has to apply `orientation`."""
    img = pyvips.Image.black(120, 80, bands=3).linear(1, [30, 60, 200], uchar=True)
    img = img.copy(interpretation="srgb").draw_rect(RED, 0, 0, 24, 24, fill=True)
    img = img.draw_rect(GREEN, 72, 40, 16, 24, fill=True)
    undo = {
        1: lambda i: i, 2: lambda i: i.fliphor(), 3: lambda i: i.rot180(),
        4: lambda i: i.flipver(), 5: lambda i: i.rot90().fliphor(), 6: lambda i: i.rot270(),
        7: lambda i: i.rot90().flipver(), 8: lambda i: i.rot90(),
    }  # fmt: skip
    return undo[orientation](img)


def green_box(img: pyvips.Image) -> tuple[float, float, float, float]:
    px = img.numpy()[..., :3].astype(int)
    ys, xs = np.nonzero((px[..., 1] > 150) & (px[..., 0] < 100) & (px[..., 2] < 100))
    h, w = px.shape[:2]
    return (
        xs.min() / w, ys.min() / h,
        (xs.max() + 1 - xs.min()) / w, (ys.max() + 1 - ys.min()) / h,
    )  # fmt: skip


def is_red(img: pyvips.Image, x: int = 6, y: int = 6) -> bool:
    r, g, b = img.getpoint(x, y)[:3]
    return bool(r > 200 and g < 80 and b < 80)


def _ifd(entries: list[tuple[int, int, int, bytes]], base: int) -> bytes:
    """A little-endian EXIF directory at offset `base`; entries: tag, type, count, value."""
    head, data = struct.pack("<H", len(entries)), b""
    free = base + 2 + 12 * len(entries) + 4
    for tag, kind, count, raw in sorted(entries):
        value = raw.ljust(4, b"\0")
        if len(raw) > 4:
            value = struct.pack("<I", free + len(data))
            data += raw + b"\0" * (len(raw) % 2)
        head += struct.pack("<HHI", tag, kind, count) + value
    return head + bytes(4) + data


def _text(tag: int, value: str) -> tuple[int, int, int, bytes]:
    return tag, 2, len(value) + 1, value.encode() + b"\0"


def camera_exif(
    orientation: int = 1,
    note: str = "IMG:PowerShot A70 JPEG",
    extra: bytes = b"",
    make: str = "Canon",
    notes: Callable[[int], bytes] | None = None,
) -> bytes:
    """An EXIF block as a camera writes it. Its maker notes: a Canon one that says `note`, with
    `extra` in a tag nobody knows, or what `notes` returns for their offset."""

    def canon(base: int) -> bytes:
        rows = [_text(6, note), _text(9, "Some Owner")]
        return _ifd([*rows, (0xEEEE, 7, len(extra), extra)] if extra else rows, base)

    build = notes or canon

    def exif(base: int) -> bytes:
        dates = [_text(0x9003, "2004:08:14 15:22:31"), _text(0x9004, "2004:08:14 15:22:31")]
        size = len(build(0))
        start = len(_ifd([*dates, (0x927C, 7, size, bytes(size))], 0)) - size - size % 2
        return _ifd([*dates, (0x927C, 7, size, build(base + start))], base)

    def first(at: int) -> bytes:
        rows = [_text(0x10F, make), _text(0x110, "Canon PowerShot A70")]
        rows += [(0x112, 3, 1, struct.pack("<H", orientation)), _text(0x132, "2004:08:14 15:22:31")]
        return _ifd([*rows, (0x8769, 4, 1, struct.pack("<I", at))], 8)

    at = 8 + len(first(0))
    return b"II*\0\x08\0\0\0" + first(at) + exif(at)


def segment(marker: int, body: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body


def camera_jpeg(path: Path, *segments: bytes, orientation: int = 1, **kw: str) -> Path:
    plain: bytes = picture(orientation).jpegsave_buffer(Q=95, keep="none", no_subsample=True)
    exif = segment(0xE1, b"Exif\0\0" + camera_exif(orientation, **kw))
    path.write_bytes(plain[:2] + (b"".join(segments) or exif) + plain[2:])
    return path


def tag_file(path: Path, *args: str) -> None:
    subprocess.run(["exiftool", "-q", "-overwrite_original", *args, str(path)], check=True)


def image_data(path: Path) -> bytes:
    """A JPEG without its APP and comment segments: everything a decoder uses, byte by byte."""
    raw, out, at = path.read_bytes(), b"", 2
    while raw[at + 1] != 0xDA:
        end = at + 2 + int.from_bytes(raw[at + 2 : at + 4], "big")
        if not (0xE0 <= raw[at + 1] <= 0xEF or raw[at + 1] == 0xFE):
            out += raw[at:end]
        at = end
    return out + raw[at:]


def everything(path: Path, *args: str) -> dict[str, Any]:
    cmd = ["exiftool", "-j", "-a", "-G1", "-s", "-struct", "-charset", "exif=utf8", *args]
    out = subprocess.run(
        [*cmd, "--System:all", "--ExifTool:all", "--Composite:all", str(path)],
        capture_output=True, encoding="utf-8", check=True,
    )  # fmt: skip
    doc = json.loads(out.stdout)[0]
    return {k: v[0] if isinstance(v, list) and len(v) == 1 else v for k, v in doc.items()}


def disc_photo(**kw: Any) -> Photo:
    """A disc photo of a file by `camera_jpeg`, accepted as it is; `original_*` go to its file."""
    own: dict[str, Any] = {"taken_at": "2004-08-14T15:22:31", "lat": None, "lon": None}
    own |= {k.removeprefix("original_"): v for k, v in kw.items() if k.startswith("original_")}
    mine: dict[str, Any] = {
        "id": "p", "rotation": 0, "date_kind": "exact", "date_from": "2004-08-14",
        "date_to": "2004-08-14", "date_from_album": False, "place_from_album": False,
    }  # fmt: skip
    mine |= {k: v for k, v in kw.items() if not k.startswith("original_")}
    size = (120, 80) if own.get("orientation", 1) < 5 else (80, 120)
    defaults = {"orientation": 1, "hint_open": False, "width": size[0], "height": size[1]}
    return Photo(**mine, original=PhotoOriginal(**(defaults | own)))


def sent(src: Path, photo: Photo, *faces: Face, **kw: Any) -> Path:
    before = src.read_bytes()
    out = metadata.write_original(src, src.with_name(f"sent{src.suffix}"), photo, faces, **kw)
    assert src.read_bytes() == before
    if out.suffix == ".jpg":  # what follows the picture may go
        assert image_data(src).startswith(image_data(out))
        assert (pyvips.Image.new_from_file(str(out), access="random").numpy()
                == pyvips.Image.new_from_file(str(src), access="random").numpy()).all()  # fmt: skip
    return out


def date_tags(path: Path) -> dict[str, Any]:
    return {k: v for k, v in everything(path, "-time:all").items() if k != "SourceFile"}


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("orientation", range(1, 9))
def test_compose_and_stored_box_match_libvips(orientation: int, rotation: int) -> None:
    stored = picture(orientation)
    shown = picture().rot(f"d{rotation}")
    tag = metadata.compose(orientation, rotation)
    tagged = stored.copy()
    tagged.set_type(pyvips.GValue.gint_type, "orientation", tag)
    assert (tagged.autorot().numpy() == shown.numpy()).all()
    got = metadata.stored_box(green_box(shown), tag)
    assert got == pytest.approx(green_box(stored))


def test_the_examples_of_the_plan() -> None:
    assert (metadata.compose(6, 90), metadata.compose(5, 90)) == (3, 2)


@needs_exiftool
@pytest.mark.parametrize(
    ("orientation", "turn", "tag"), [(6, 0, 6), (6, 90, 3), (5, 0, 5), (5, 90, 2)]
)
def test_a_turn_is_the_orientation_tag_and_regions_lie_on_the_face(
    tmp_path: Path, orientation: int, turn: int, tag: int
) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg", orientation=orientation)
    tag_file(src, f"-XMP-tiff:Orientation#={orientation}")
    photo = disc_photo(rotation=turn, original_orientation=orientation)
    out = sent(src, photo, Face("Ayşe", green_box(picture().rot(f"d{turn}"))))
    got = everything(out, "-n", "-all:all")
    assert got["IFD0:Orientation"] == tag
    assert got.get("XMP-tiff:Orientation", tag) == tag
    stored = pyvips.Image.new_from_file(str(out))
    upright = stored.autorot().rot(f"d{(360 - turn) % 360}")
    assert (upright.width, upright.height) == (120, 80) and is_red(upright)
    info = got["XMP-mwg-rs:RegionInfo"]
    dims = info["AppliedToDimensions"]
    assert (dims["W"], dims["H"]) == (stored.width, stored.height)
    [region] = info["RegionList"]
    x, y, w, h = green_box(stored)
    area = [region["Area"][k] for k in "XYWH"]
    assert region["Name"] == "Ayşe"
    assert area == pytest.approx([x + w / 2, y + h / 2, w, h], abs=0.02)


EVERY_DATE = (
    "-DateTimeOriginal=2004:08:14 15:22:31", "-CreateDate=2004:08:14 15:22:31",
    "-ModifyDate=2004:08:14 15:22:31", "-SubSecTimeOriginal=12", "-SubSecTimeDigitized=12",
    "-OffsetTimeOriginal=+03:00", "-OffsetTimeDigitized=+03:00", "-GPSDateStamp=2004:08:14",
    "-GPSTimeStamp=12:22:31", "-IPTC:DateCreated=2004:08:14", "-IPTC:TimeCreated=15:22:31",
    "-IPTC:DigitalCreationDate=2004:08:14", "-XMP-photoshop:DateCreated=2004:08:14 15:22:31",
    "-XMP-xmp:CreateDate=2004:08:14 15:22:31", "-XMP-exif:DateTimeOriginal=2004:08:14 15:22:31",
    "-XMP-dc:Date=2004:08:14", "-XMP-xmp:MetadataDate=2004:08:14 15:22:31",
)  # fmt: skip


@needs_exiftool
@pytest.mark.parametrize(
    "change",
    [
        {},  # the day of the file
        {"date_kind": "none", "original_hint_open": True},
        {"date_kind": "year", "date_from": "1990-01-01", "date_from_album": True,
         "original_hint_open": True},
    ],
)  # fmt: skip
def test_the_files_date_stays(tmp_path: Path, change: dict[str, Any]) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg")
    tag_file(src, *EVERY_DATE)
    before = date_tags(src)
    out = sent(src, disc_photo(**change))
    assert date_tags(out) == before and len(before) >= len(EVERY_DATE) - 1
    tags = everything(out)
    assert tags["ExifIFD:DateTimeOriginal"] == "2004:08:14 15:22:31"
    assert tags["Canon:CanonImageType"] == "IMG:PowerShot A70 JPEG"  # maker notes too
    assert tags["IFD0:Model"] == "Canon PowerShot A70"


@needs_exiftool
@pytest.mark.parametrize(
    ("change", "left"),
    [
        (
            {"date_from": "1999-05-01", "date_to": "1999-05-01"},
            {"ExifIFD:DateTimeOriginal": "1999:05:01 12:00:00",
             "XMP-photoshop:DateCreated": "1999:05:01", "XMP-dc:Date": "1999:05:01"},
        ),
        (
            {"date_kind": "year", "date_from": "1999-01-01", "date_to": "1999-12-31"},
            {"XMP-photoshop:DateCreated": 1999, "XMP-dc:Date": 1999},
        ),
        # the album's date, after the hint was dismissed
        (
            {"date_kind": "month", "date_from": "1999-05-01", "date_from_album": True},
            {"XMP-photoshop:DateCreated": "1999:05", "XMP-dc:Date": "1999:05"},
        ),
        ({"date_kind": "none"}, {}),  # cleared, or the hint dismissed
    ],
)  # fmt: skip
@pytest.mark.parametrize("place", ["exif", "app12", "notes", "both"])
def test_another_date_leaves_nothing_of_the_old_one(
    tmp_path: Path, change: dict[str, Any], left: dict[str, Any], place: str
) -> None:
    note = "taken 2004:08:14" if place in ("notes", "both") else "IMG:PowerShot A70 JPEG"
    segments = [segment(0xE1, b"Exif\0\0" + camera_exif(note=note))]
    if place in ("app12", "both"):  # as Olympus and Agfa wrote it; exiftool cannot change it
        segments.append(segment(0xEC, b"[picture info]\rTimeDate=1092497000\rShutter=1\r\0"))
    src = camera_jpeg(tmp_path / "original-1.jpg", *segments)
    tag_file(src, *EVERY_DATE, "-Keywords=beach", "-UserComment=sunny")
    assert any(day in src.read_bytes() for day in OLD_DAY)
    out = sent(src, disc_photo(**change))
    assert out.suffix == ".jpg"
    assert date_tags(out) == left
    raw = out.read_bytes()
    assert not any(day in raw for day in OLD_DAY) and b"1092497000" not in raw
    tags = everything(out)
    assert tags["IFD0:Model"] == "Canon PowerShot A70" and tags["ExifIFD:UserComment"] == "sunny"
    assert tags["IPTC:Keywords"] == ["beach", "ImmaScan"]
    assert "Canon:CanonImageType" not in tags


EVERY_PLACE = (
    "-GPSLatitude=40.18", "-GPSLatitudeRef=N", "-GPSLongitude=29.06", "-GPSLongitudeRef=E",
    "-GPSAltitude=101", "-XMP-exif:GPSLatitude=40.18", "-XMP-exif:GPSLongitude=29.06",
    "-IPTC:City=Eskiyer", "-IPTC:Sub-location=Eskiyer", "-IPTC:Country-PrimaryLocationName=Eskiyer",
    "-XMP-photoshop:City=Eskiyer", "-XMP-photoshop:State=Eskiyer", "-XMP-photoshop:Country=Eskiyer",
    "-XMP-iptcCore:Location=Eskiyer", "-XMP-iptcExt:LocationShownCity=Eskiyer",
    "-XMP-iptcExt:LocationCreatedCity=Eskiyer",
)  # fmt: skip
AT = {"original_lat": 40.18, "original_lon": 29.06}


@needs_exiftool
def test_the_files_place_stays_changes_or_goes(tmp_path: Path) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg")
    tag_file(src, *EVERY_PLACE)

    def places(**kw: Any) -> dict[str, Any]:
        out = sent(src, disc_photo(**(AT | kw)))
        tags = everything(out, "-n", "-location:all")
        assert everything(out)["ExifIFD:DateTimeOriginal"] == "2004:08:14 15:22:31"
        gone = b"Eskiyer" not in out.read_bytes()
        out.unlink()
        return tags | {"old names gone": gone}

    before = everything(src, "-n", "-location:all") | {"old names gone": False}
    del before["SourceFile"]
    waiting = places(original_hint_open=True)
    album = places(original_hint_open=True, place_from_album=True, lat=1.0, lon=2.0, place_name="X")
    unnamed = places(lat=40.18, lon=29.06, place_name="40.18000, 29.06000")
    for got in (waiting, album, unnamed):
        assert {k: v for k, v in got.items() if k != "SourceFile"} == before

    applied = places(lat=40.18, lon=29.06, place_name="Bursa, Bursa, Türkiye")
    assert applied["GPS:GPSAltitude"] == 101 and applied["old names gone"]
    assert applied["XMP-photoshop:City"] == "Bursa"
    moved = places(lat=-33.9, lon=-70.6, place_name="Santiago, Chile")
    assert (moved["GPS:GPSLatitude"], moved["GPS:GPSLatitudeRef"]) == (pytest.approx(33.9), "S")
    assert "GPS:GPSAltitude" not in moved and "XMP-exif:GPSLatitude" not in moved
    assert moved["old names gone"] and moved["XMP-photoshop:City"] == "Santiago"
    cleared = places()
    assert cleared.keys() == {"SourceFile", "old names gone"} and cleared["old names gone"]


@needs_exiftool
def test_the_files_own_keywords_come_first_and_each_once(tmp_path: Path) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg")
    own = ["beach", "True", "1.10", "007", "ImmaScan"]
    tag_file(
        src, *(f"-IPTC:Keywords={k}" for k in own), *(f"-XMP-dc:Subject={k}" for k in own),
        "-XMP-lr:HierarchicalSubject=Trips|beach",
    )  # fmt: skip
    out = sent(src, disc_photo(), Face("Ayşe", (0.1, 0.1, 0.2, 0.2)))

    def lines(tag: str) -> list[str]:
        cmd = ["exiftool", "-s3", "-sep", "@@", f"-{tag}", str(out)]
        return subprocess.run(cmd, capture_output=True, encoding="utf-8").stdout.strip().split("@@")

    assert lines("IPTC:Keywords") == lines("XMP-dc:Subject") == [*own, "Ayşe"]
    rest = ["True", "1.10", "007", "ImmaScan"]
    assert lines("XMP-lr:HierarchicalSubject") == ["Trips|beach", *rest, "People|Ayşe"]
    assert lines("XMP-digiKam:TagsList") == ["Trips/beach", *rest, "People/Ayşe"]


@needs_exiftool
@pytest.mark.parametrize("charset", ["latin", "utf8"])
@pytest.mark.parametrize("change", [{}, {"date_kind": "none"}])  # added to, or rebuilt
def test_unlabelled_iptc_text_reads_the_same_afterwards(
    tmp_path: Path, charset: str, change: dict[str, Any]
) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg")
    text = "Çay bahçesi" if charset == "latin" else "Çay bahçesi, şeker"
    word = "bahçe" if charset == "latin" else "ağaç"
    tag_file(src, "-charset", f"iptc={charset}", f"-Caption-Abstract={text}", f"-Keywords={word}")
    assert text.encode(charset if charset == "utf8" else "latin1") in src.read_bytes()
    tags = everything(sent(src, disc_photo(**change), Face("Işıl", (0.1, 0.1, 0.2, 0.2))))
    assert tags["IPTC:Caption-Abstract"] == text
    assert tags["IPTC:Keywords"] == [word, "ImmaScan", "Işıl"]
    assert word in tags["XMP-digiKam:TagsList"]


OTHERS = (
    "-XMP-mwg-rs:RegionInfo={AppliedToDimensions={W=120,H=80,Unit=pixel},RegionList=[{"
    "Name=Ali Veli,Type=Face,Area={X=0.5,Y=0.5,W=0.1,H=0.1,Unit=normalized}}]}",
    "-XMP-MP:RegionInfoMP={Regions=[{PersonDisplayName=Can Ali,"
    "Rectangle=0.1|, 0.1|, 0.2|, 0.2}]}",
    "-XMP-iptcExt:PersonInImage=Ali Veli", "-XPKeywords=beach;Ali Veli", "-XMP-dc:Title=Ali Veli",
    "-IPTC:Keywords=beach", "-IPTC:Keywords=Ali Veli", "-XMP-dc:Subject=beach",
    "-XMP-dc:Subject=Can Ali", "-XMP-lr:HierarchicalSubject=People|Ece",
    "-XMP-lr:HierarchicalSubject=Trips|beach", "-XMP-digiKam:TagsList=People/Ece",
    "-XMP-microsoft:LastKeywordXMP=People/Ece", "-XMP-microsoft:LastKeywordXMP=beach",
)  # fmt: skip


@needs_exiftool
@pytest.mark.parametrize("strip", [False, True])
def test_text_that_is_not_utf8_keeps_its_bytes(tmp_path: Path, strip: bool) -> None:
    """Old programs wrote the code page of the PC into the EXIF text."""
    src = camera_jpeg(tmp_path / "original-1.jpg")
    texts = {"ImageDescription": "Çay bahçesi", "Artist": "Müjde", "Copyright": "© Çınar 2004"}
    tag_file(src, "-charset", "exif=turkish", *(f"-IFD0:{k}={v}" for k, v in texts.items()))
    tag_file(src, "-XMP-iptcExt:PersonInImage=Müjde", "-XMP-dc:Title=Tea")
    assert all(v.encode("cp1254") in src.read_bytes() for v in texts.values())
    out = sent(src, disc_photo(date_kind="none"), strip_faces=strip)
    raw = out.read_bytes()
    assert b"2004:08:14" not in raw  # the tags were rebuilt
    there = {k for k, v in texts.items() if v.encode("cp1254") in raw}
    assert there == texts.keys() - ({"Artist"} if strip else set())  # a name is still found
    assert everything(out)["XMP-dc:Title"] == "Tea"


@needs_exiftool
def test_leave_out_names_also_removes_the_names_of_the_file(tmp_path: Path) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg")
    tag_file(src, *OTHERS, "-XMP-digiKam:TagsList=People/Unknown", "-LightSource=Unknown")
    ours = Face("Ayşe", (0.1, 0.1, 0.2, 0.2))
    out = sent(src, disc_photo(), ours, strip_faces=True)
    tags = everything(out)
    text = json.dumps(tags, ensure_ascii=False)
    assert not any(name in text for name in ("Ali", "Can ", "Ece", "Ayşe", "People", "Region"))
    assert tags["IPTC:Keywords"] == tags["XMP-dc:Subject"] == ["beach", "ImmaScan"]
    assert tags["IFD0:XPKeywords"] == "beach" and tags["ExifIFD:LightSource"] == "Unknown"
    assert tags["XMP-lr:HierarchicalSubject"] == ["Trips|beach", "ImmaScan"]
    out.unlink()

    tags = everything(sent(src, disc_photo(), ours))  # not asked for: people are added
    assert tags["XMP-iptcExt:PersonInImage"] == ["Ali Veli", "Ayşe"]
    [region] = tags["XMP-mwg-rs:RegionInfo"]["RegionList"]
    assert region["Name"] == "Ayşe" and "XMP-MP:RegionInfoMP" not in tags


@needs_exiftool
def test_without_names_of_ours_the_files_regions_stay(tmp_path: Path) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg")
    tag_file(src, *OTHERS)
    tags = everything(sent(src, disc_photo()))
    assert tags["XMP-mwg-rs:RegionInfo"] == everything(src)["XMP-mwg-rs:RegionInfo"]
    assert "XMP-MP:RegionInfoMP" in tags and tags["XMP-iptcExt:PersonInImage"] == "Ali Veli"


@needs_exiftool
@pytest.mark.parametrize("damage", ["cut", "zeroed", "junk"])
def test_a_damaged_jpeg_is_sent_with_its_bytes(tmp_path: Path, damage: str) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg")
    raw = src.read_bytes()
    middle = len(raw) - 300
    src.write_bytes(
        {"cut": raw[:middle], "zeroed": raw[:middle] + bytes(100) + raw[middle + 100 :],
         "junk": raw + b"junk" * 9}[damage]
    )  # fmt: skip
    out = sent(src, disc_photo())
    assert out.suffix == ".jpg" and image_data(out) == image_data(src)
    out.unlink()
    out = sent(src, disc_photo(date_kind="none"))
    assert out.suffix == ".jpg" and date_tags(out) == {}
    assert len(image_data(out)) == len(image_data(src)) - (36 if damage == "junk" else 0)


def broken_exif() -> bytes:
    exif = bytearray(camera_exif(6))
    exif[8:10] = b"\xff\xff"  # 65535 entries
    return segment(0xE1, b"Exif\0\0" + bytes(exif))


@needs_exiftool
@pytest.mark.parametrize("cut", [0, 300])
def test_a_broken_tag_block_is_rebuilt(tmp_path: Path, cut: int) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg", broken_exif())
    src.write_bytes(src.read_bytes()[: src.stat().st_size - cut])
    out = sent(src, disc_photo(rotation=90, original_taken_at=None))
    assert out.suffix == ".jpg"
    tags = everything(out, "-n")
    assert tags["IFD0:Orientation"] == 6 and tags["IPTC:Keywords"] == "ImmaScan"
    assert tags["ExifIFD:DateTimeOriginal"] == "2004:08:14 12:00:00"


@needs_exiftool
def test_a_rebuilt_file_keeps_its_colours(tmp_path: Path) -> None:
    cmyk = picture().icc_transform("cmyk", input_profile="srgb")
    plain = cmyk.jpegsave_buffer(keep="icc")
    src = tmp_path / "original-1.jpg"
    src.write_bytes(plain[:2] + broken_exif() + plain[2:])
    out = sent(src, disc_photo(date_kind="none"))
    a, b = (pyvips.Image.new_from_file(str(p)) for p in (src, out))
    assert a.interpretation == b.interpretation == "cmyk"
    assert a.get("icc-profile-data") == b.get("icc-profile-data")
    assert (a.numpy() == b.numpy()).all()


@needs_exiftool
def test_refused_twice_a_png_with_the_tags_is_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg", orientation=6)
    real, refused = metadata._exiftool, []

    def refuse(*args: str, **kw: bool) -> str:
        if args[args.index("-o") + 1].endswith("sent.jpg") if "-o" in args else False:
            refused.append(args)
            return ""
        return real(*args, **kw)

    monkeypatch.setattr(metadata, "_exiftool", refuse)
    photo = disc_photo(rotation=90, original_orientation=6)
    shown = imaging.open_master(src, access="random").rot90()
    out = metadata.write_original(
        src, tmp_path / "sent.jpg", photo, [Face("Ayşe", green_box(shown))], version="1"
    )
    assert len(refused) == 2  # edited, rebuilt
    assert out == tmp_path / "sent.png" and not (tmp_path / "sent.jpg").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["original-1.jpg", "sent.png"]
    assert (pyvips.Image.new_from_file(str(out)).numpy() == shown.numpy()).all()
    tags = everything(out, "-n")
    assert tags["ExifIFD:DateTimeOriginal"] == "2004:08:14 15:22:31"
    assert tags["IFD0:Model"] == "Canon PowerShot A70" and tags.get("IFD0:Orientation", 1) == 1
    assert tags["XMP-iptcExt:PersonInImage"] == "Ayşe"
    x, y, w, h = green_box(shown)
    [region] = tags["XMP-mwg-rs:RegionInfo"]["RegionList"]
    assert [region["Area"][k] for k in "XY"] == pytest.approx([x + w / 2, y + h / 2], abs=1e-4)


@needs_exiftool
def test_a_picture_gets_date_and_place_even_when_its_file_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(path: Path) -> Any:
        raise MetadataError("exiftool: no answer")

    monkeypatch.setattr(metadata, "_read", unreadable)
    src = camera_jpeg(tmp_path / "original-1.jpg")
    photo = disc_photo(date_kind="none", original_hint_open=True, **AT)
    tags = everything(metadata.write_original(src, tmp_path / "a.jpg", photo), "-n")
    assert tags["ExifIFD:DateTimeOriginal"] == "2004:08:14 15:22:31"
    assert tags["GPS:GPSLatitude"] == pytest.approx(40.18)


@needs_exiftool
@pytest.mark.parametrize("suffix", [".png", ".tif"])
def test_png_and_tiff_originals_keep_their_pixels(tmp_path: Path, suffix: str) -> None:
    src = tmp_path / f"original-1{suffix}"
    picture(6).write_to_file(str(src))
    tag_file(src, *EVERY_DATE, "-Make=Canon", "-Orientation#=6")
    out = sent(src, disc_photo(rotation=90, original_orientation=6, date_kind="none"))
    assert out.suffix == suffix
    a, b = (pyvips.Image.new_from_file(str(p)) for p in (src, out))
    assert (a.numpy() == b.numpy()).all()
    tags = everything(out, "-n")
    assert tags["IFD0:Orientation"] == 3 and tags["IFD0:Make"] == "Canon"
    assert date_tags(out) == {} and tags["IPTC:Keywords"] == "ImmaScan"


@needs_exiftool
def test_the_further_pages_of_a_tiff_lose_the_date_too(tmp_path: Path) -> None:
    src = tmp_path / "original-1.tif"
    pages = picture().join(picture(), "vertical").copy()
    pages.set_type(pyvips.GValue.gint_type, "page-height", 80)
    pages.tiffsave(str(src), page_height=80)
    tag_file(src, "-IFD0:ModifyDate=2004:08:14 15:22:31", "-IFD1:ModifyDate=2004:08:14 15:22:31")
    out = sent(src, disc_photo(date_kind="none"))
    assert out.suffix == ".tif" and pyvips.Image.new_from_file(str(out)).get("n-pages") == 2
    assert date_tags(out) == {} and OLD_DAY[0] not in out.read_bytes()


@needs_exiftool
def test_a_corrected_photo_carries_the_cameras_tags(tmp_path: Path) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg", orientation=6)
    tag_file(
        src, *EVERY_DATE, *EVERY_PLACE, *OTHERS, "-XMP-tiff:Orientation#=6", "-ExifImageWidth=80",
        "-XMP-xmp:Rating=4", "-ColorSpace#=65535",
    )  # fmt: skip
    render = tmp_path / "render.jpg"
    picture().jpegsave(str(render), keep="none")
    face = Face("Ayşe", (0.6, 0.5, 0.2, 0.2))
    out = tmp_path / "out.jpg"
    photo = disc_photo(original_orientation=6, **AT)  # its place was cleared
    metadata.write(render, out, photo, [face], version="1", carry=src)
    tags = everything(out, "-n")
    assert (tags["IFD0:Make"], tags["IFD0:Model"]) == ("Canon", "Canon PowerShot A70")
    assert tags["ExifIFD:DateTimeOriginal"] == "2004:08:14 15:22:31"
    assert "Canon:CanonImageType" not in tags and tags["XMP-xmp:Rating"] == 4
    assert tags.get("IFD0:Orientation", 1) == 1 and "XMP-tiff:Orientation" not in tags
    assert tags.get("ExifIFD:ExifImageWidth", 120) == 120
    assert "Eskiyer" not in json.dumps(tags) and not any(":GPSL" in k for k in tags)
    [region] = tags["XMP-mwg-rs:RegionInfo"]["RegionList"]
    assert region["Area"]["X"] == pytest.approx(0.7)  # the render's own pixels: upright
    assert tags["IPTC:Keywords"][:2] == ["beach", "Ali Veli"]
    out.unlink()

    photo = disc_photo(date_kind="none", original_orientation=6)
    metadata.write(render, out, photo, [face], version="1", carry=src, strip_faces=True)
    assert date_tags(out) == {} and not re.search(rb"Ali|Ece|Ay\xc5\x9fe", out.read_bytes())
    assert (pyvips.Image.new_from_file(str(out)).numpy()
            == pyvips.Image.new_from_file(str(render)).numpy()).all()  # fmt: skip


@needs_exiftool
def test_a_photo_that_is_no_disc_photo_has_no_original(tmp_path: Path) -> None:
    src = camera_jpeg(tmp_path / "a.jpg")
    with pytest.raises(MetadataError, match="no original"):
        metadata.write_original(src, tmp_path / "b.jpg", Photo(date_kind="none"))


# --- pictures inside the file ---


def mpo(first: Path, second: Path, path: Path) -> Path:
    """Two JPEGs in one file, as a camera with two lenses writes them."""
    a, b = first.read_bytes(), second.read_bytes()

    def index(size: int, start: int) -> bytes:
        images = struct.pack("<IIIHH", 0x20030000, size, 0, 0, 0)
        images += struct.pack("<IIIHH", 0, len(b), start, 0, 0)
        rows = [
            (0xB000, 7, 4, b"0100"),
            (0xB001, 4, 1, struct.pack("<I", 2)),
            (0xB002, 7, 32, images),
        ]
        return segment(0xE2, b"MPF\0II*\0\x08\0\0\0" + _ifd(rows, 8))

    at = 4 + int.from_bytes(a[4:6], "big")  # behind the EXIF segment
    size = len(a) + len(index(0, 0))
    path.write_bytes(a[:at] + index(size, size - at - 8) + a[at:] + b)
    return path


CHANGES: list[tuple[dict[str, Any], dict[str, Any]]] = [
    ({"description": "New"}, {}),
    ({"date_from": "1999-05-01"}, {}),
    ({"date_kind": "none"}, {}),
    ({"lat": 1.0, "lon": 2.0, "place_name": "Elsewhere"}, {}),
    ({}, {"strip_faces": True}),
]


@needs_exiftool
def test_the_second_picture_of_an_mpo_stays_when_nothing_is_removed(tmp_path: Path) -> None:
    second = camera_jpeg(tmp_path / "second.jpg")
    first = camera_jpeg(tmp_path / "first.jpg")
    tag_file(first, "-XMP-dc:Description=Same")
    src = mpo(first, second, tmp_path / "original-1.jpg")
    out = sent(src, disc_photo(description="Same"))
    assert image_data(out) == image_data(src) and out.read_bytes().endswith(second.read_bytes())
    docs = everything(out, "-ee", "-G3:1", "-DateTimeOriginal")
    assert len([k for k in docs if k.startswith("Doc")]) == 1  # and the index still finds it


@needs_exiftool
@pytest.mark.parametrize(("change", "options"), CHANGES)
def test_the_second_picture_of_an_mpo_goes_with_what_is_removed(
    tmp_path: Path, change: dict[str, Any], options: dict[str, Any]
) -> None:
    second = camera_jpeg(tmp_path / "second.jpg")
    tag_file(second, *EVERY_PLACE, *OTHERS)
    first = camera_jpeg(tmp_path / "first.jpg")
    tag_file(first, "-XMP-dc:Description=Old")
    src = mpo(first, second, tmp_path / "original-1.jpg")
    out = sent(src, disc_photo(**change), **options)
    raw = out.read_bytes()
    assert out.suffix == ".jpg" and raw.count(b"\xff\xd8\xff") == 1
    assert b"Eskiyer" not in raw and b"Ali Veli" not in raw and b"MPF\0" not in raw
    assert not any(k.startswith("Doc") for k in everything(out, "-ee", "-G3:1"))
    assert everything(out)["IFD0:Model"] == "Canon PowerShot A70"


@needs_exiftool
@pytest.mark.parametrize(
    "kind", ["thumbnail", "photoshop", "xmp", "gimage", "namespace", "unknown", "notes", "video"]
)
def test_no_other_inner_picture_keeps_the_old_date(tmp_path: Path, kind: str) -> None:
    small = camera_jpeg(tmp_path / "small.jpg")
    inner = small.read_bytes()
    exif = camera_exif()
    if kind == "notes":  # a preview in the maker notes, in a tag exiftool does not know
        exif = camera_exif(extra=inner)
    segments = [segment(0xE1, b"Exif\0\0" + exif)]
    if kind == "namespace":  # a program nobody knows
        rdf = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
        packet = (
            f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="{rdf}">'
            '<rdf:Description rdf:about="" xmlns:q="http://example.org/q/">'
            f"<q:Preview>{base64.b64encode(inner).decode()}</q:Preview>"
            "</rdf:Description></rdf:RDF></x:xmpmeta>"
        )
        segments.append(segment(0xE1, b"http://ns.adobe.com/xap/1.0/\0" + packet.encode()))
    if kind == "unknown":  # a camera's own block
        segments.append(segment(0xE7, b"PREVIEW\0" + inner))
    src = camera_jpeg(tmp_path / "original-1.jpg", *segments)
    if kind == "video":  # a clip behind the picture
        src.write_bytes(src.read_bytes() + b"\0\0\0\x18ftypmp42" + bytes(12) + OLD_DAY[0])
    tags = {"thumbnail": "ThumbnailImage", "photoshop": "Photoshop:PhotoshopThumbnail",
            "xmp": "XMP-xmp:ThumbnailImage", "gimage": "XMP-GImage:ImageData"}  # fmt: skip
    if kind in tags:
        tag_file(src, f"-{tags[kind]}<={small}")
    assert len(src.read_bytes()) > len(inner) + 1000 or kind == "video"
    kept = sent(src, disc_photo())  # nothing is removed: it stays
    assert len(kept.read_bytes()) > len(src.read_bytes()) - 200
    kept.unlink()
    out = sent(src, disc_photo(date_kind="none"))
    raw = out.read_bytes()
    assert out.suffix == ".jpg" and OLD_DAY[0] not in raw and raw.count(b"\xff\xd8\xff") == 1
    assert b"/9j/" not in raw  # "/9j/": a JPEG as base64
    assert everything(out)["IFD0:Model"] == "Canon PowerShot A70"


@needs_exiftool
def test_an_old_date_is_found_where_only_the_inner_picture_has_one(tmp_path: Path) -> None:
    inner = camera_jpeg(tmp_path / "small.jpg").read_bytes()
    src = tmp_path / "original-1.jpg"
    plain = picture().jpegsave_buffer(keep="none")
    src.write_bytes(plain[:2] + segment(0xE7, b"PREVIEW\0" + inner) + plain[2:])
    out = sent(src, disc_photo(date_from="1999-05-01", original_taken_at=None))
    assert out.suffix == ".jpg" and OLD_DAY[0] not in out.read_bytes()


@needs_exiftool
@pytest.mark.parametrize("case", ["removed", "added", "untouched"])
def test_a_place_hidden_in_an_inner_picture(tmp_path: Path, case: str) -> None:
    small = camera_jpeg(tmp_path / "small.jpg")
    tag_file(small, *EVERY_PLACE)
    preview = segment(0xE7, b"PREVIEW\0" + small.read_bytes())
    exif = segment(0xE1, b"Exif\0\0" + camera_exif())
    src = camera_jpeg(tmp_path / "original-1.jpg", exif, preview)
    assert not any("GPS" in k for k in everything(src, "-ee"))  # exiftool does not see it
    change = {"removed": AT, "added": {"lat": 1.0, "lon": 2.0, "place_name": "X"}, "untouched": {}}
    out = sent(src, disc_photo(**change[case]))
    assert out.suffix == ".jpg" and (b"Eskiyer" in out.read_bytes()) == (case == "untouched")
    if case == "untouched":
        assert image_data(out) == image_data(src) and preview in out.read_bytes()
        assert everything(out)["Canon:CanonImageType"] == "IMG:PowerShot A70 JPEG"


@needs_exiftool
def test_a_cut_file_with_a_broken_tag_block_keeps_its_bytes(tmp_path: Path) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg", broken_exif())
    src.write_bytes(src.read_bytes()[:-300])
    out = sent(src, disc_photo())  # nothing is removed
    assert out.suffix == ".jpg" and image_data(out) == image_data(src)


@needs_exiftool
def test_a_corrected_photo_does_not_carry_a_preview_with_the_old_date(tmp_path: Path) -> None:
    inner = camera_jpeg(tmp_path / "small.jpg").read_bytes()
    exif = segment(0xE1, b"Exif\0\0" + camera_exif(extra=inner))
    src = camera_jpeg(tmp_path / "original-1.jpg", exif)
    render, out = tmp_path / "render.jpg", tmp_path / "out.jpg"
    picture().jpegsave(str(render), keep="none")
    metadata.write(render, out, disc_photo(date_kind="none"), carry=src)
    assert OLD_DAY[0] not in out.read_bytes()
    assert everything(out)["IFD0:Model"] == "Canon PowerShot A70"


# --- names, and limits ---


@needs_exiftool
@pytest.mark.parametrize(
    "tags",
    [
        ["-XMP-acdsee-rs:ACDSeeRegionName=Ali Veli", "-XMP-acdsee-rs:ACDSeeRegionType=Face"],
        ["-XMP-iptcExt:ImageRegion={Name=Ali Veli,RId=1}"],
        ["-XMP-iptcExt:PersonInImageWDetails={PersonName=Ali Veli,PersonDescription=uncle}"],
        ["-XMP-iptcExt:PersonHeard={Name=Ali Veli}"],
        ["-XMP-mediapro:People=Ali Veli"],
        ["-XMP-expressionmedia:People=Ali Veli"],
        ["-XMP-getty:Personality=Ali Veli"],
        ["-XMP-prism:Person=Ali Veli"],
        ["-XMP-mediapro:CatalogSets=People|Ali Veli"],
    ],
)
def test_a_name_from_any_tag_is_found_in_the_keywords(tmp_path: Path, tags: list[str]) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg")
    words = [
        f"-{k}={v}" for k in ("IPTC:Keywords", "XMP-dc:Subject") for v in ("beach", "Ali Veli")
    ]
    categories = '<Categories><Category Assigned="1">Ali Veli</Category></Categories>'
    tag_file(src, *tags, *words, f"-XMP-acdsee:Categories={categories}")
    assert src.read_bytes().count(b"Ali Veli") == 4
    out = sent(src, disc_photo(), strip_faces=True)
    assert out.suffix == ".jpg" and b"Ali Veli" not in out.read_bytes()
    got = everything(out)
    assert got["IPTC:Keywords"] == got["XMP-dc:Subject"] == ["beach", "ImmaScan"]
    assert b"uncle" not in out.read_bytes()


@needs_exiftool
def test_a_name_in_the_maker_notes_goes_with_them(tmp_path: Path) -> None:
    name = b"Ali Veli".ljust(20, b"\0")
    # a count, then name, position and age of each face
    faces = struct.pack("<HH", 1, 0) + name + struct.pack("<4H", 1, 2, 3, 4) + bytes(20)
    rows = [(0x61, 7, len(faces), faces), (0x66, 7, 64, b"Bebek".ljust(64, b"\0"))]
    note = b"Panasonic\0\0\0"
    exif = camera_exif(make="Panasonic", notes=lambda base: note + _ifd(rows, base + 12))
    src = camera_jpeg(tmp_path / "original-1.jpg", segment(0xE1, b"Exif\0\0" + exif))
    tag_file(src, "-Keywords=beach", "-Keywords=Ali Veli", "-Keywords=Bebek")
    before = everything(src)
    assert before["Panasonic:RecognizedFace1Name"] == "Ali Veli"
    assert before["Panasonic:BabyName"] == "Bebek"
    out = sent(src, disc_photo(), strip_faces=True)
    assert out.suffix == ".jpg" and everything(out)["IPTC:Keywords"] == ["beach", "ImmaScan"]
    assert b"Ali Veli" not in out.read_bytes() and b"Bebek" not in out.read_bytes()
    out.unlink()
    assert everything(sent(src, disc_photo()))["Panasonic:BabyName"] == "Bebek"


@needs_exiftool
def test_a_name_with_a_semicolon_is_found_whole_and_in_parts(tmp_path: Path) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg")
    words = ("beach", "Ali;Veli", "Veli", "Ayşe;Can", "Trips/ali")
    keywords = [f"-{k}={v}" for k in ("IPTC:Keywords", "XMP-dc:Subject") for v in words]
    region = "-XMP-mwg-rs:RegionInfo={RegionList=[{Name=Ali;Veli,Type=Face}]}"
    tag_file(src, "-charset", "iptc=utf8", region, *keywords, "-XPKeywords=beach;Ali;Veli",
             "-Artist=veli", "-Copyright=Studio Foto", "-XMP-dc:Title=Ali;Veli")  # fmt: skip
    out = sent(src, disc_photo(), Face("Can;Ece", (0.1, 0.1, 0.2, 0.2)), strip_faces=True)
    assert out.suffix == ".jpg" and not re.search(rb"(?i)ali|veli|ece|can;", out.read_bytes())
    tags = everything(out)
    assert tags["IPTC:Keywords"] == tags["XMP-dc:Subject"] == ["beach", "ImmaScan"]
    assert tags["IFD0:XPKeywords"] == "beach" and tags["IFD0:Copyright"] == "Studio Foto"


# --- what a removal leaves alone ---

KEPT = (
    "-EXIF:ISO=100", "-EXIF:FNumber=2.8", "-EXIF:ExposureTime=1/125", "-EXIF:FocalLength=35",
    "-EXIF:Flash#=1", "-EXIF:WhiteBalance#=1", "-EXIF:LensModel=35mm", "-EXIF:Artist=Foto Çelik",
    "-EXIF:Copyright=Studio", "-IFD0:XResolution=180", "-EXIF:ColorSpace#=1",
    "-EXIF:UserComment=güneşli", "-EXIF:ImageDescription=Piknik", "-EXIF:XPComment=not",
    "-XMP-xmp:Rating=4", "-XMP-dc:Creator=Foto Çelik", "-XMP-dc:Title=Yaz",
    "-XMP-dc:Description=Piknik\nçay", "-XMP-dc:Rights=Studio", "-IPTC:Headline=Yaz",
    "-IPTC:Keywords=beach",
)  # fmt: skip


@needs_exiftool
@pytest.mark.parametrize("suffix", [".jpg", ".png", ".tif"])
@pytest.mark.parametrize("gone", ["date", "place", "names", "text"])
def test_what_was_not_removed_survives(tmp_path: Path, suffix: str, gone: str) -> None:
    src = tmp_path / f"original-1{suffix}"
    img = picture(6).icc_transform("p3", input_profile="srgb")
    img.set_type(pyvips.GValue.gint_type, "orientation", 6)
    img.write_to_file(str(src))
    tag_file(src, "-charset", "iptc=utf8", *EVERY_DATE, *EVERY_PLACE, *KEPT, *OTHERS[:3])
    before = everything(src)
    here = {"lat": 40.18, "lon": 29.06, **AT, "original_orientation": 6}
    change: dict[str, Any] = {
        "date": {"date_kind": "none"}, "place": {"lat": None, "lon": None},
        "names": {}, "text": {"description": "Yeni"},
    }[gone]  # fmt: skip
    out = sent(src, disc_photo(**(here | change)), strip_faces=gone == "names")
    assert out.suffix == suffix
    after = everything(out)
    a, b = (pyvips.Image.new_from_file(str(p)) for p in (src, out))
    assert (a.numpy() == b.numpy()).all() and b.get("orientation") == 6
    assert a.get("icc-profile-data") == b.get("icc-profile-data")

    lost = {k for k in before if after.get(k) != before[k] and not k.startswith(("File:", "PNG:"))}
    texts = metadata.TEXTS if gone == "text" else set()
    dates = {k for k in date_tags(src) if gone == "date"}
    places = {k for k in everything(src, "-location:all") if gone == "place"}
    names = {"XMP-mwg-rs:RegionInfo", "XMP-MP:RegionInfoMP", "XMP-iptcExt:PersonInImage"}
    allowed = texts | dates | places | (names if gone == "names" else set())
    allowed |= {"SourceFile", "XMP-x:XMPToolkit", "XMP-dc:Subject", "IPTC:Keywords"}
    allowed |= {"IPTC:CodedCharacterSet", "IFD0:StripOffsets", "Photoshop:IPTCDigest"}
    assert lost <= allowed, {k: (before[k], after.get(k)) for k in lost - allowed}
    if gone == "text":
        assert "Piknik" not in json.dumps(after) and "Yaz" not in json.dumps(after)
        assert after["XMP-dc:Description"] == after["IFD0:ImageDescription"] == "Yeni"


@needs_exiftool
def test_a_png_keeps_only_the_parts_of_its_picture(tmp_path: Path) -> None:
    inner = b"prVt" + camera_jpeg(tmp_path / "small.jpg").read_bytes()
    src = tmp_path / "original-1.png"
    picture().pngsave(str(src))
    raw = src.read_bytes()
    chunk = struct.pack(">I", len(inner) - 4) + inner + struct.pack(">I", zlib.crc32(inner))
    src.write_bytes(raw[:33] + chunk + raw[33:] + inner)
    assert OLD_DAY[0] in sent(src, disc_photo()).read_bytes()
    (tmp_path / "sent.png").unlink()
    out = sent(src, disc_photo(date_kind="none"))
    assert out.suffix == ".png" and OLD_DAY[0] not in out.read_bytes()


@needs_exiftool
def test_a_tiff_with_a_tag_that_cannot_be_removed_is_sent_as_a_png(tmp_path: Path) -> None:
    src = tmp_path / "original-1.tif"
    rows = [(256, 3, 1, b"\x02\0"), (257, 3, 1, b"\x02\0"), (258, 3, 1, b"\x08\0"),
            (259, 3, 1, b"\x01\0"), (262, 3, 1, b"\x01\0"), (273, 4, 1, struct.pack("<I", 4)),
            (277, 3, 1, b"\x01\0"), (278, 3, 1, b"\x02\0"), (279, 4, 1, struct.pack("<I", 4)),
            (0xC5D8, 7, 10, OLD_DAY[0])]  # fmt: skip
    src.write_bytes(b"II*\0\x08\0\0\0" + _ifd(rows, 8))
    size = {"original_width": 2, "original_height": 2}
    assert sent(src, disc_photo(**size)).suffix == ".tif"
    (tmp_path / "sent.tif").unlink()
    out = metadata.write_original(src, tmp_path / "sent.tif", disc_photo(date_kind="none", **size))
    assert out.suffix == ".png" and OLD_DAY[0] not in out.read_bytes()


@needs_exiftool
def test_every_tag_for_a_person_that_exiftool_knows_is_covered() -> None:
    groups = {"XMP", "IPTC", "EXIF", "MakerNotes", "XML", "FlashPix", "Photoshop", "PNG"}
    listed = subprocess.run(["exiftool", "-listx", "-s"], capture_output=True, encoding="utf-8")
    word = re.compile(r"Person|People|Face|Region|Baby|Subject.*Name|Celebrity")
    names, block = set(), ""
    for line in listed.stdout.splitlines():
        if m := re.search(r"<table name='[^']*' g0='([^']*)'", line):
            block = m[1]
        elif (
            (m := re.search(r"<tag id='[^']*' name='([^']*)'", line))
            and block in groups
            and word.search(m[1])
            and re.search(r"(Name|People|Person|Personality|PersonInImage|PersonHeard)$", m[1])
        ):
            names.add(m[1])
    assert {"ACDSeeRegionName", "RecognizedFace1Name", "Face8Name", "People"} <= names
    others = {
        # a role, a place or a term, not a person; and two settings of a camera
        "ImageRegionCtypeName", "ImageRegionRoleName", "PersonInImageCvTermName",
        "RatingRegionCountryName", "RatingRegionLocationName",
        "LimitAF-AreaModeSelAutoPeople", "LimitAF-AreaModeSelWideLPeople",
    }  # fmt: skip
    assert {n for n in names if not metadata.NAMES.fullmatch(n)} <= others


@needs_exiftool
@pytest.mark.parametrize("limit", ["OUTPUT", "MEMORY"])
def test_a_file_with_huge_tags_is_sent_as_a_picture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg")
    huge = tmp_path / "huge.txt"
    huge.write_text("A" * (12 << 20))
    tag_file(src, f"-XMP-dc:Description<={huge}")
    if limit == "MEMORY":
        monkeypatch.setattr(exiftool, "OUTPUT", 1 << 30)
        monkeypatch.setattr(exiftool, "MEMORY", 64 << 20)
    shown = imaging.open_master(src, access="random").numpy()
    out = metadata.write_original(src, tmp_path / "sent.jpg", disc_photo())
    assert out.suffix == ".png" and out.stat().st_size < 1 << 20
    assert (pyvips.Image.new_from_file(str(out)).numpy() == shown).all()
    assert everything(out)["ExifIFD:DateTimeOriginal"] == "2004:08:14 15:22:31"

    render, new = tmp_path / "render.jpg", tmp_path / "new.jpg"
    picture().jpegsave(str(render), keep="none")
    metadata.write(render, new, disc_photo(), carry=src)  # the same limits for a corrected photo
    assert everything(new)["ExifIFD:DateTimeOriginal"] == "2004:08:14 15:22:31"


@needs_exiftool
@pytest.mark.parametrize("low", ["0", "1"])
def test_a_tiff_of_many_tiles_is_edited_unless_memory_is_low(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, low: str
) -> None:
    """The limit is lowered: 100,000 tiles take 88 MB, the real one is reached at about 130,000."""
    monkeypatch.setenv("IMMASCAN_LOW_MEMORY", low)
    monkeypatch.setattr(exiftool, "MEMORY", 76 << 20)
    src = tmp_path / "original-1.tif"
    img = pyvips.Image.identity().replicate(16, 6400).copy(interpretation="b-w")
    img.tiffsave(str(src), tile=True, tile_width=16, tile_height=16)
    photo = disc_photo(original_width=4096, original_height=6400, date_kind="none")
    out = metadata.write_original(src, tmp_path / "sent.tif", photo)
    assert out.suffix == (".png" if low == "1" else ".tif")
    if low == "0":
        got = pyvips.Image.new_from_file(str(out))
        assert (got.numpy() == img.numpy()).all() and got.get("tile-width") == 16


def test_exiftool_is_stopped_after_its_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "exiftool"
    script.write_text("#!/bin/sh\nexec sleep 30\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    with pytest.raises(exiftool.ExiftoolError, match="stopped"):
        exiftool.run("-ver", seconds=0.2)


# --- one exiftool for many files -----------------------------------------------------------


def kept() -> int:
    return int(exiftool._own.kept.pid)


@needs_exiftool
def test_a_kept_exiftool_answers_like_a_new_one(tmp_path: Path) -> None:
    src = camera_jpeg(tmp_path / "Çeşme 1.jpg")
    calls = [
        ("-j", "-Make", "-DateTimeOriginal", str(src)),
        ("-charset", "iptc=utf8", "-j", "-Make", str(src), "-execute", "-j", "-Model", str(src)),
        ("-q", "-j", "-Make", str(src)),
        ("-Nonsense=1", str(src)),
        ("-j", str(tmp_path / "none.jpg")),
        ("-j", "-Make", str(tmp_path / "two\nlines.jpg")),  # goes to an exiftool of its own
    ]
    alone = [exiftool.run(*c) for c in calls]
    assert [code for code, _, _ in alone] == [0, 0, 0, 1, 1, 1]
    with exiftool.keep():
        assert exiftool.run(*calls[0]) == alone[0]
        first = kept()
        assert [exiftool.run(*c) for c in calls] == alone
        assert kept() == first
    assert exiftool._own.kept is None and not Path(f"/proc/{first}").exists()


@needs_exiftool
def test_a_file_that_ends_the_kept_exiftool_costs_the_next_one_nothing(tmp_path: Path) -> None:
    good, bad = camera_jpeg(tmp_path / "good.jpg"), camera_jpeg(tmp_path / "bad.jpg")
    text = tmp_path / "text"
    text.write_text("{ready1}\n" * (1 << 21))
    tag_file(bad, f"-XMP-dc:Description<={text}")
    ask = ("-j", "-Make", "-Description")
    with exiftool.keep():
        want = exiftool.run(*ask, str(good))
        for limits in ({"output": 1 << 20}, {"seconds": 0.0}):
            with pytest.raises(exiftool.ExiftoolError, match="stopped"):
                exiftool.run(*ask, str(bad), **limits)  # type: ignore[arg-type]
            assert exiftool.run(*ask, str(good)) == want
        code, out, _ = exiftool.run(*ask, str(bad), memory=64 << 20)
        assert code == 1 and not out.endswith("}]\n")  # without memory it ends in mid-answer
        assert exiftool.run(*ask, str(good)) == want
        os.kill(kept(), signal.SIGKILL)
        time.sleep(0.2)
        assert exiftool.run(*ask, str(good)) == want
        small = kept()
        exiftool.run(*ask, str(bad), output=64 << 20, memory=512 << 20)
        assert exiftool.run(*ask, str(good)) == want and kept() != small  # what it held is free


@needs_exiftool
def test_the_kept_exiftool_ends_with_a_killed_worker() -> None:
    code = (
        "import os; from immascan_api import exiftool as e; k = e.keep(); k.__enter__();"
        "e.run('-ver'); print(e._own.kept.pid, flush=True); os.kill(os.getpid(), 9)"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == -9
    end = time.monotonic() + 10
    while Path(f"/proc/{int(done.stdout)}").exists() and time.monotonic() < end:
        time.sleep(0.05)
    assert not Path(f"/proc/{int(done.stdout)}").exists()


BARE = b"\xff\xfe\x00\x04hi"  # a comment instead of EXIF


@needs_exiftool
def test_a_file_without_exif_takes_a_date_and_a_face_from_the_kept_exiftool(tmp_path: Path) -> None:
    src = camera_jpeg(tmp_path / "original-1.jpg", BARE)
    dated = {"date_from": "1999-01-02", "date_to": "1999-01-02", "original_taken_at": None}
    with exiftool.keep():
        out = sent(src, disc_photo(**dated), Face("Ayşe", (0.1, 0.1, 0.2, 0.2)))
    [region] = everything(out)["XMP-mwg-rs:RegionInfo"]["RegionList"]
    assert out.suffix == ".jpg" and region["Name"] == "Ayşe"


@needs_exiftool
@pytest.mark.parametrize("first", ["disc photo", "scan"])
def test_a_face_we_write_does_not_cost_the_next_file_its_own(tmp_path: Path, first: str) -> None:
    ours, nxt = Face("Ayşe", (0.1, 0.1, 0.2, 0.2)), camera_jpeg(tmp_path / "original-2.jpg")
    tag_file(nxt, *OTHERS)
    src = camera_jpeg(tmp_path / "original-1.jpg")
    with exiftool.keep():
        if first == "scan":
            metadata.write(src, tmp_path / "scan.jpg", disc_photo(), [ours])
        else:
            sent(src, disc_photo(), ours).unlink()
        out = sent(nxt, disc_photo(date_kind="none", date_from=None, date_to=None))
    assert everything(out)["XMP-mwg-rs:RegionInfo"] == everything(nxt)["XMP-mwg-rs:RegionInfo"]


@needs_exiftool
def test_a_mixed_set_comes_out_the_same_from_one_exiftool(tmp_path: Path) -> None:
    files = {
        "plain": camera_jpeg(tmp_path / "1.jpg"), "bare": camera_jpeg(tmp_path / "2.jpg", BARE),
        "regions": camera_jpeg(tmp_path / "3.jpg", orientation=6),
        "full": camera_jpeg(tmp_path / "4.jpg"), "png": tmp_path / "5.png",
    }  # fmt: skip
    picture().write_to_file(str(files["png"]))
    tag_file(files["regions"], *OTHERS)
    for name in ("full", "png"):
        tag_file(files[name], "-charset", "iptc=utf8", *EVERY_DATE, *EVERY_PLACE, *KEPT, *OTHERS)
    face, no_date = Face("Ayşe", (0.1, 0.1, 0.2, 0.2)), {"date_kind": "none"}
    place = {"lat": 40.18, "lon": 29.06, "place_name": "Bursa, Bursa, Turkey"}
    todo: list[tuple[str, dict[str, Any], bool, bool]] = [  # change, our face, names left out
        ("regions", no_date, False, False), ("plain", {}, True, False),
        ("regions", {}, False, False), ("bare", {}, True, False), ("full", {}, True, True),
        ("full", place, False, False), ("png", no_date, True, False),
        ("full", no_date, True, False),
        ("regions", {"description": "Yeni", "rotation": 90}, False, False),
        ("png", place, False, False), ("bare", no_date, False, False),
    ]  # fmt: skip

    def one(name: str, change: dict[str, Any], ours: bool, strip: bool) -> tuple[str, str]:
        src = files[name]
        out = metadata.write_original(
            src, tmp_path / f"sent{src.suffix}", disc_photo(**change), [face] * ours,
            strip_faces=strip,
        )  # fmt: skip
        assert out.suffix == src.suffix
        digest = hashlib.sha256(out.read_bytes()).hexdigest()
        out.unlink()
        return name, digest

    alone = [one(*x) for x in todo]
    with exiftool.keep():
        assert [one(*x) for x in todo] == alone
        assert [one(*x) for x in todo[::-1]] == alone[::-1]


def test_turkish_letters_are_one_name() -> None:
    for a, b in (("IŞIL", "Işıl"), ("İbrahim", "ibrahim"), ("ışıl", "IŞIL")):
        assert metadata._names_one(a, metadata._parts(b))
