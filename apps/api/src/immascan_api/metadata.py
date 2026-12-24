"""Write a photo's metadata into an exported file with exiftool (GPL: run as a subprocess only).

`build_tags` maps a photo to exiftool tags; `write` copies `src` to `dst` with them applied.
`write_original` does the same for the file a disc photo came as (m36): its picture data stays as it
is. The file keeps all it has as long as nothing has to be removed from it; else its metadata is
built anew from the tags named here, so that no old value is left in a place nobody thought of.
Tags travel in a JSON import file (`-j=`), not on the command line: it carries newlines and
structures (face regions) without escaping, and no value ever reaches a shell.
"""

import base64
import contextlib
import json
import logging
import mmap
import re
import tempfile
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyvips

from immascan_api import dates, exiftool, imaging, lowmem
from immascan_api.jobs import JobError
from immascan_api.models import Photo

log = logging.getLogger(__name__)
IPTC_CAPTION_BYTES = 2000  # IPTC:Caption-Abstract cannot hold more
IPTC_KEYWORD_BYTES = 64  # and IPTC:Keywords holds 64 bytes per keyword
# no more than reading an original takes (555 MB); a TIFF of 200 MP in 16 px tiles needs 384
EDIT_MEMORY = 512 << 20
# a clockwise turn as the EXIF orientation that shows the unturned pixels upright
ORIENTATION = {
    0: "Horizontal (normal)",
    90: "Rotate 90 CW",
    180: "Rotate 180",
    270: "Rotate 270 CW",
}
# EXIF orientation -> exiftool's name for it, and -> the one after a further clockwise turn
ORIENTATIONS = (
    "Horizontal (normal)", "Mirror horizontal", "Rotate 180", "Mirror vertical",
    "Mirror horizontal and rotate 270 CW", "Rotate 90 CW", "Mirror horizontal and rotate 90 CW",
    "Rotate 270 CW",
)  # fmt: skip
CLOCKWISE = {1: 6, 6: 3, 3: 8, 8: 1, 2: 7, 7: 4, 4: 5, 5: 2}
# tags of other programs and cameras that hold the name of a person, to find it in the keywords;
# test_metadata_export compares this with exiftool's own list of tags
NAMES = re.compile(
    r"((ACDSee|Image)?Region|PersonInImage|PersonHeard|Face\d?|RecognizedFace\d|Baby)Name"
    r"|RegionPersonDisplayName|PersonInImage|PersonHeard|Person|People|Personality"
)
LISTS = ("IPTC:Keywords", "XMP-dc:Subject", "XMP-lr:HierarchicalSubject", "XMP-digiKam:TagsList")
PEOPLE = "XMP-iptcExt:PersonInImage"
REGION_INFO = "XMP-mwg-rs:RegionInfo"


def _keys(table: str) -> set[str]:
    """Keys of `Tags` from lines of a group and its names."""
    lines = [line.split() for line in table.splitlines()]
    return {f"{line[0]}:{name}" for line in lines if line for name in line[1:]}


# --- what a file keeps when something has to be removed from it: nothing but these ---
# how the picture was taken, and how to show and print it
SETTINGS = _keys("""
    IFD0 Make Model Software XResolution YResolution ResolutionUnit YCbCrPositioning
    ExifIFD ExposureTime FNumber ExposureProgram ISO SensitivityType RecommendedExposureIndex
    ExifIFD ExifVersion ComponentsConfiguration CompressedBitsPerPixel ShutterSpeedValue
    ExifIFD ApertureValue BrightnessValue ExposureCompensation MaxApertureValue SubjectDistance
    ExifIFD MeteringMode LightSource Flash FocalLength SubjectArea FlashpixVersion FlashEnergy
    ExifIFD FocalPlaneXResolution FocalPlaneYResolution FocalPlaneResolutionUnit ExposureIndex
    ExifIFD SensingMethod FileSource SceneType CustomRendered ExposureMode WhiteBalance Contrast
    ExifIFD DigitalZoomRatio FocalLengthIn35mmFormat SceneCaptureType GainControl Saturation
    ExifIFD Sharpness SubjectDistanceRange LensInfo LensMake LensModel Gamma
    XMP-aux Lens
    XMP-xmp Rating
""")
# true only of the file's own pixels, not of a picture made from them
PIXELS = _keys("""
    ExifIFD ColorSpace ExifImageWidth ExifImageHeight
    InteropIFD InteropIndex InteropVersion
""")
DATES = _keys("""
    IFD0 ModifyDate
    ExifIFD DateTimeOriginal CreateDate SubSecTime SubSecTimeOriginal SubSecTimeDigitized
    ExifIFD OffsetTime OffsetTimeOriginal OffsetTimeDigitized
    GPS GPSDateStamp GPSTimeStamp
    IPTC DateCreated TimeCreated DigitalCreationDate DigitalCreationTime
    XMP-xmp CreateDate ModifyDate MetadataDate
    XMP-exif DateTimeOriginal DateTimeDigitized
    XMP-photoshop DateCreated
    XMP-dc Date
""")
POSITION = _keys("""
    GPS GPSVersionID GPSLatitude GPSLatitudeRef GPSLongitude GPSLongitudeRef GPSAltitude
    GPS GPSAltitudeRef GPSImgDirection GPSImgDirectionRef GPSMapDatum
    XMP-exif GPSLatitude GPSLongitude GPSAltitude GPSAltitudeRef
""")
PLACES = _keys("""
    IPTC City Sub-location Province-State Country-PrimaryLocationName Country-PrimaryLocationCode
    XMP-photoshop City State Country
    XMP-iptcCore Location CountryCode
""")
CREDITS = _keys("""
    IFD0 Artist Copyright XPAuthor
    IPTC By-line CopyrightNotice Credit
    XMP-dc Creator Rights
""")
CAPTIONS = {"XMP-dc:Description", "IFD0:ImageDescription", "IPTC:Caption-Abstract"}
TEXTS = CAPTIONS | _keys("""
    IFD0 XPTitle XPSubject XPComment
    ExifIFD UserComment
    IPTC ObjectName Headline
    XMP-dc Title
    XMP-photoshop Headline
""")  # titles too: Windows writes one text as both
# structures, copied whole when they hold nothing but these fields
REGIONS = {
    REGION_INFO: _keys("""
        XMP-mwg-rs RegionName RegionType RegionAreaX RegionAreaY RegionAreaW RegionAreaH
        XMP-mwg-rs RegionAreaUnit RegionAppliedToDimensionsW RegionAppliedToDimensionsH
        XMP-mwg-rs RegionAppliedToDimensionsUnit
    """),
    "XMP-MP:RegionInfoMP": _keys("XMP-MP RegionPersonDisplayName RegionRectangle"),
}
LOCATIONS = {
    f"XMP-iptcExt:{s}": _keys(f"""
        XMP-iptcExt {s}City {s}CountryCode {s}CountryName {s}LocationName {s}ProvinceState
        XMP-iptcExt {s}Sublocation {s}WorldRegion
    """)
    for s in ("LocationShown", "LocationCreated")
}
# exiftool adds these by itself
ADDED = _keys("""
    IPTC ApplicationRecordVersion EnvelopeRecordVersion
    XMP-x XMPToolkit
    Photoshop IPTCDigest
    GPS GPSVersionID
    ExifIFD ColorSpace
""")
# how a page of a TIFF is stored ("IFD" for any of them)
STORAGE = _keys("""
    IFD SubfileType OldSubfileType ImageWidth ImageHeight BitsPerSample Compression FillOrder
    IFD PhotometricInterpretation StripOffsets StripByteCounts RowsPerStrip SamplesPerPixel
    IFD MinSampleValue MaxSampleValue SMinSampleValue SMaxSampleValue SampleFormat ExtraSamples
    IFD PlanarConfiguration Predictor TileWidth TileLength TileOffsets TileByteCounts T4Options
    IFD T6Options ColorMap TransferFunction WhitePoint PrimaryChromaticities InkSet NumberofInks
    IFD JPEGTables YCbCrCoefficients YCbCrSubSampling YCbCrPositioning ReferenceBlackWhite
    IFD GrayResponseUnit GrayResponseCurve PageNumber Orientation XResolution YResolution
    IFD ResolutionUnit
""")
STORAGE_GROUPS = {"PNG", "PNG-pHYs", "JFIF", "Adobe"}  # `_bare` lets nothing else through there
# JPEG segments (frame, tables, restarts) and PNG chunks (also colours, resolution) of the picture
JPEG_PICTURE = {*range(0xC0, 0xD0), 0xDB, 0xDC, 0xDD, 0xDE, 0xDF}
PNG_PICTURE = b"IHDR PLTE IDAT IEND tRNS cHRM gAMA iCCP sBIT sRGB cICP pHYs bKGD".split()
TAG_BLOCK = re.compile(rb"Exif\0\0|http://ns\.adobe\.com/|Photoshop 3\.0\0")

CONTROLS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffe\uffff]")  # no XML can hold them
COORDINATES = re.compile(r"^-?\d+(\.\d+)?, ?-?\d+(\.\d+)?$")  # a place named by the map picker


class MetadataError(Exception):
    pass


@dataclass(frozen=True)
class Face:
    """A named face: `box` is the normalised (x, y, w, h) of its top-left corner and size."""

    name: str
    box: tuple[float, float, float, float]


@dataclass(frozen=True)
class Tag:
    """A tag read from a file: exiftool's family 0 and 2 groups and the values, exactly as text."""

    block: str
    topic: str
    values: list[str]


Tags = dict[str, Tag]  # by family 1 group and name: "ExifIFD:DateTimeOriginal"


@dataclass(frozen=True)
class Own:
    """What a file says itself: its tags, those of the pictures inside it (by document too: "Doc1
    GPS:GPSLatitude"), and the charset of its IPTC text."""

    tags: Tags
    inner: Tags
    charset: str = "utf8"


def compose(orientation: int, rotation: int) -> int:
    """The EXIF orientation of a file that has `orientation`, turned clockwise by `rotation`."""
    for _ in range(rotation // 90):
        orientation = CLOCKWISE[orientation]
    return orientation


def stored_box(
    box: tuple[float, float, float, float], tag: int
) -> tuple[float, float, float, float]:
    """A normalised box on the picture as shown, on the stored pixels of a file with orientation
    `tag`."""
    x, y, w, h = box
    if tag >= 5:  # shown on its side
        x, y, w, h = y, x, h, w
    if tag in (2, 3, 7, 8):
        x = 1 - x - w
    if tag in (3, 4, 6, 7):
        y = 1 - y - h
    return x, y, w, h


def keeps_date(photo: Photo) -> bool:
    """Whether the date tags of the file a disc photo came as stay. Else they all go, and the
    photo's own date, if it has one, is written."""
    if (o := photo.original) is None:
        return False
    if o.taken_at is None:  # the user was never shown a date of the file: none was turned down
        return photo.date_kind == "none"
    if o.hint_open and not o.date_settled and (photo.date_kind == "none" or photo.date_from_album):
        return True  # still offered: neither taken nor turned down
    return photo.date_kind == "exact" and photo.date_from == o.taken_at[:10]


def _same_place(photo: Photo) -> bool:
    if (o := photo.original) is None:
        return False
    if o.lat is None or o.lon is None or photo.lat is None or photo.lon is None:
        return False
    near = 1e-5  # a metre: coordinates pass through the web app
    return abs(o.lat - photo.lat) <= near and abs(o.lon - photo.lon) <= near


def keeps_place(photo: Photo) -> bool:
    """`keeps_date` for the file's GPS tags."""
    if (o := photo.original) is None:
        return False
    unset = photo.lat is None and not photo.place_name
    if o.lat is None:
        return unset
    open_ = o.hint_open and not o.place_settled
    return _same_place(photo) or (open_ and (unset or photo.place_from_album))


def _tag(s: str) -> str:
    """A name as one level of a hierarchical tag (`|` and `/` separate levels)."""
    return s.replace("|", " ").replace("/", " ")


def _truncate(s: str, nbytes: int) -> str:
    return s.encode()[:nbytes].decode(errors="ignore")


def build_tags(
    photo: Photo,
    faces: Sequence[Face] = (),
    *,
    version: str = "dev",
    size: tuple[int, int] | None = None,
    master: bool = False,
) -> dict[str, Any]:
    """exiftool tags for `photo`; `size` (pixels) is needed when `faces` is not empty. For the
    `master` (never rotated in its pixels) the rotation becomes the EXIF orientation and face
    regions are left out (their boxes are on the oriented, restored image); names stay."""
    tags: dict[str, Any] = {"XMP-xmp:CreatorTool": f"ImmaScan v{version}"}
    if master:
        tags["IFD0:Orientation"] = ORIENTATION[photo.rotation or 0]
    keywords = ["ImmaScan"]

    kind, a = photo.date_kind, photo.date_from
    label = dates.label(kind, a, photo.date_to, photo.date_text)
    if label and a:
        # only exact dates are a real EXIF timestamp; noon keeps the day in any time zone
        if kind == "exact":
            tags["EXIF:DateTimeOriginal"] = f"{a.replace('-', ':')} 12:00:00"
        if kind in ("exact", "month", "year"):  # XMP dates may be partial: 1975, 1975:06
            partial = a.replace("-", ":")[: {"exact": 10, "month": 7, "year": 4}[kind]]
            tags["XMP-photoshop:DateCreated"] = partial
            tags["XMP-dc:Date"] = partial
        else:  # seasons, decades and ranges have no date form: the text becomes a keyword
            keywords.append(label)

    if photo.lat is not None and photo.lon is not None:
        tags |= {
            "GPS:GPSLatitude": abs(photo.lat),
            "GPS:GPSLatitudeRef": "N" if photo.lat >= 0 else "S",
            "GPS:GPSLongitude": abs(photo.lon),
            "GPS:GPSLongitudeRef": "E" if photo.lon >= 0 else "W",
        }
    if (name := photo.place_name) and not COORDINATES.match(name):
        tags["XMP-iptcCore:Location"] = name
        tags["XMP-iptcExt:LocationShownLocationName"] = name
        parts = [p.strip() for p in name.split(",") if p.strip()]
        # shortcut: a guess from the GeoNames display form "Name, Region, Country"; longer names
        # (Nominatim) and mountains or lakes would put the wrong thing in City, so those get
        # Location only. Upgrade by keeping the candidate's feature class with the photo.
        if 2 <= len(parts) <= 3:
            tags["XMP-photoshop:City"] = tags["XMP-iptcExt:LocationShownCity"] = parts[0]
            tags["XMP-photoshop:Country"] = tags["XMP-iptcExt:LocationShownCountryName"] = parts[-1]

    if text := photo.description:
        tags["XMP-dc:Description"] = tags["EXIF:ImageDescription"] = text
        tags["IPTC:Caption-Abstract"] = _truncate(text, IPTC_CAPTION_BYTES)

    names = list(dict.fromkeys(f.name for f in faces))
    keywords += names
    # Immich reads TagsList first, then HierarchicalSubject, then Keywords and uses only the first
    # one present, so all three carry every keyword (06-api); people are also nested under People.
    tags["IPTC:Keywords"] = [_truncate(k, IPTC_KEYWORD_BYTES) for k in keywords]  # XMP keeps all
    tags["XMP-dc:Subject"] = keywords
    plain = [k.replace("|", " ").replace("/", " ") for k in keywords[: len(keywords) - len(names)]]
    tags["XMP-lr:HierarchicalSubject"] = plain + [f"People|{_tag(n)}" for n in names]
    tags["XMP-digiKam:TagsList"] = plain + [f"People/{_tag(n)}" for n in names]
    tags["IPTC:CodedCharacterSet"] = "UTF8"
    if names:
        tags["XMP-iptcExt:PersonInImage"] = names
    if names and not master:
        if size is None:
            raise ValueError("size is required to write face regions")
        tags[REGION_INFO] = {
            "AppliedToDimensions": {"W": size[0], "H": size[1], "Unit": "pixel"},
            "RegionList": [
                {  # MWG areas are centred; our boxes are top-left based
                    "Area": {
                        "X": round(f.box[0] + f.box[2] / 2, 6),
                        "Y": round(f.box[1] + f.box[3] / 2, 6),
                        "W": round(f.box[2], 6),
                        "H": round(f.box[3], 6),
                        "Unit": "normalized",
                    },
                    "Name": f.name,
                    "Type": "Face",
                }
                for f in faces
            ],
        }
    return dict(_clean(tags))


def _clean(v: Any) -> Any:
    """`v` without `CONTROLS`, and without what was nothing else."""
    if isinstance(v, str):
        return CONTROLS.sub("", v)
    if isinstance(v, list):
        return [c for x in v if (c := _clean(x)) != ""]
    if isinstance(v, dict):
        return {k: c for k, x in v.items() if (c := _clean(x)) != ""}
    return v


def _literal(v: Any) -> Any:
    """exiftool decodes a JSON string that starts with `base64:`; encode those so that user
    text (a description, a name) is always written as typed."""
    if isinstance(v, str):
        return "base64:" + base64.b64encode(v.encode()).decode() if v.startswith("base64:") else v
    if isinstance(v, list):
        return [_literal(x) for x in v]
    if isinstance(v, dict):
        return {k: _literal(x) for k, x in v.items()}
    return v


def _exiftool(
    *args: str, strict: bool = True, edit: bool = False, seconds: float = exiftool.SECONDS
) -> str:
    """Its output. Not `strict`: the caller finds out what was refused. `edit`: it may take more
    memory, unless there is little."""
    memory = EDIT_MEMORY if edit and not lowmem.active() else None
    charsets = ("-charset", "filename=utf8", "-charset", "exif=utf8")
    try:
        code, out, err = exiftool.run(*charsets, *args, memory=memory, seconds=seconds)
    except exiftool.ExiftoolError as e:
        raise MetadataError(f"exiftool: {e}") from e
    if not strict:
        return out
    # exiftool exits 0 on warnings, e.g. a tag it refused to write; here that means lost data
    problems = [ln for ln in (out + err).splitlines() if ln.startswith(("Warning", "Error"))]
    problems = [p for p in problems if "[minor]" not in p]
    if code or problems:
        raise MetadataError("exiftool: " + "; ".join(problems or [f"exit {code}"])[:300])
    return out


def _put(
    src: Path | None,
    dst: Path,
    tags: dict[str, Any],
    *args: str,
    strict: bool = True,
    seconds: float = exiftool.SECONDS,
) -> None:
    """Write `src` with `args` and then `tags` to `dst`; without `src` a new file, an XMP."""
    with tempfile.TemporaryDirectory() as tmp:
        spec = Path(tmp) / "tags.json"
        # not ASCII: exiftool reads the two halves of an escaped emoji as "??????"
        text = json.dumps([{"SourceFile": "*", **_literal(tags)}], ensure_ascii=False)
        spec.write_text(text, encoding="utf-8")
        try:
            to = ("-o", str(dst), *([str(src)] if src else []))
            _exiftool(*args, f"-json={spec}", *to, strict=strict, edit=True, seconds=seconds)
        finally:
            if REGION_INFO in tags:
                # once it wrote this structure, a kept exiftool reads the fields of the next one
                # under other names; no other tag we write does that (all were tried)
                exiftool.rest()


def write(
    src: Path,
    dst: Path,
    photo: Photo,
    faces: Sequence[Face] = (),
    *,
    version: str = "dev",
    master: bool = False,
    carry: Path | None = None,
    strip_faces: bool = False,
) -> None:
    """Copy `src` to `dst` (must not exist) with the photo's metadata; `src` is untouched.
    `master`: see `build_tags`. `carry`: the file a disc photo came as; its tags go into `src`, a
    picture made from it, the way `write_original` changes them (also for `strip_faces`)."""
    src, dst = src.resolve(), dst.resolve()
    if dst.exists():
        raise MetadataError("destination exists")
    size = None
    if faces and not master:
        out = json.loads(_exiftool("-json", "-ImageWidth", "-ImageHeight", str(src)))[0]
        size = (int(out["ImageWidth"]), int(out["ImageHeight"]))
    if carry is not None:
        _write_carried(src, dst, photo, faces, version, size, carry.resolve(), strip_faces)
        return
    tags = build_tags(photo, faces, version=version, size=size, master=master)
    try:
        _put(src, dst, tags, "-charset", "iptc=utf8")
        if not dst.is_file():  # e.g. "0 image files created" without an error line
            raise MetadataError("exiftool: no output file")
    except MetadataError:
        with contextlib.suppress(OSError):
            dst.unlink()  # never leave a half-tagged file to be exported
        raise


# --- the file a disc photo came as ---------------------------------------------------------

# every value comes with a leading "=": JSON would turn the keywords 1.10 and True into 1.1 and true
READ = ("-api", "Filter=s/^/=/", "-j")
READ_ALL = (
    "-charset", "exif=utf8", *READ, "-a", "-ee", "-G:0:1:2:3", "-s", "-all:all",
    "--ICC_Profile:all", "--System:all", "--File:all", "--Composite:all", "--ExifTool:all",
)  # fmt: skip


def _list(v: Any) -> list[Any]:
    return v if isinstance(v, list) else [v]


def _unique(*parts: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(v for part in parts for v in part))


def _documents(out: str) -> list[dict[str, Any]]:
    """The JSON answers of one exiftool run: one file for each of its commands."""
    docs, rest, decoder = [], out.strip(), json.JSONDecoder()
    try:
        while rest:
            [doc], end = decoder.raw_decode(rest)
            docs.append(dict(doc))
            rest = rest[end:].lstrip()
    except (ValueError, TypeError, RecursionError) as e:
        raise MetadataError("exiftool: unreadable answer") from e
    return docs


def _tags(doc: dict[str, Any]) -> tuple[Tags, Tags]:
    """The tags of the file and those of the pictures inside it."""
    found: Tags = {}
    inner: Tags = {}
    for key, value in doc.items():
        if key.count(":") == 4:  # not SourceFile
            block, group, topic, part, name = key.split(":")
            tag = Tag(block, topic, [str(v).removeprefix("=") for v in _list(value)])
            if part == "Main":
                found[f"{group}:{name}"] = tag
            else:
                inner[f"{part} {group}:{name}"] = tag
    return found, inner


def _read(path: Path) -> Own:
    """The tags of `path`. IPTC text is taken as UTF-8 when all of it is valid UTF-8 (many programs
    write that without saying so), else as Latin 1, which exiftool assumes."""
    groups = ("-a", "-G:0:1:2:3", "-s")
    probe = ("-charset", "iptc=utf8", *READ, *groups, "-b", "-IPTC:all", str(path))
    rest = ("-execute", "-charset", "iptc=latin", *READ_ALL, str(path))
    docs = _documents(_exiftool(*probe, *rest, strict=False))
    if len(docs) != 2:
        raise MetadataError("exiftool: no answer")
    tags, inner = _tags(docs[1])
    # what is not UTF-8 comes as base64, without our "="
    if any(str(v).startswith("base64:") for x in docs[0].values() for v in _list(x)):
        return Own(tags, inner, "latin")
    return Own(tags | _tags(docs[0])[0], inner)


def _jpeg_picture(raw: mmap.mmap) -> Iterator[tuple[int, int]]:
    """The byte ranges of a JPEG that a decoder needs, with its resolution and colour profile."""
    yield 0, 2
    at = 2
    while raw[at : at + 2] != b"\xff\xda":
        if raw[at : at + 2] == b"\xff\xff":  # a fill byte
            at += 1
            continue
        size = int.from_bytes(raw[at + 2 : at + 4], "big")
        end = at + 2 + size
        if raw[at : at + 1] != b"\xff" or size < 2 or end > len(raw):
            raise MetadataError("no JPEG segment")
        kind, body = raw[at + 1], raw[at + 4 : at + 16]
        if (
            kind in JPEG_PICTURE
            or (kind == 0xE2 and body == b"ICC_PROFILE\0")
            or (kind == 0xE0 and body.startswith(b"JFIF\0") and size == 16)  # no thumbnail
            or (kind == 0xEE and body.startswith(b"Adobe") and size == 14)  # how colours are stored
        ):
            yield at, end
        at = end
    end = raw.find(b"\xff\xd9", at) + 2
    end = end if end > 1 else len(raw)  # its end may be missing
    if TAG_BLOCK.search(raw, at, end):
        raise MetadataError("tags between the scans")
    yield at, end


def _png_picture(raw: mmap.mmap) -> Iterator[tuple[int, int]]:
    yield 0, 8
    at, kind = 8, b""
    while at < len(raw) and kind != b"IEND":
        end, kind = at + 12 + int.from_bytes(raw[at : at + 4], "big"), raw[at + 4 : at + 8]
        if kind in PNG_PICTURE:
            yield at, end
        at = end


def _bare(src: Path, dst: Path) -> None:
    """Copy only the picture of a JPEG or PNG, byte by byte."""
    ranges = _jpeg_picture if src.suffix == ".jpg" else _png_picture
    with (
        src.open("rb") as f,
        mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as raw,
        dst.open("wb") as out,
    ):
        for start, end in ranges(raw):
            out.write(raw[start:end])


UNMARKED = str.maketrans({"ø": "o", "ł": "l", "đ": "d", "æ": "ae"})  # these have no mark to drop
CODE_PAGES = ("utf-8", "cp1254", "cp1252", "cp1251", "cp1253", "cp1255", "cp1256")


def _alike(text: str) -> str:
    """For comparing names: without case, and with one letter for the Turkish İ, I, ı and i."""
    return text.casefold().replace("i\u0307", "i").replace("ı", "i")


def _plain(text: str) -> str:
    """Without the marks of its letters: "Ayşe" is "ayse"."""
    split = unicodedata.normalize("NFKD", _alike(text)).translate(UNMARKED)
    return "".join(c for c in split if not unicodedata.combining(c))


def _words(name: str) -> set[str]:
    """What stands for the person in a title: all of the name, and each longer word of it."""
    whole = {p.strip() for p in re.split(r"[|/;]", unicodedata.normalize("NFC", name))}
    words = {w for p in whole for w in re.findall(r"[^\W\d_]{3,}", p)}
    return {p for p in whole if p.strip(" -")} | words


def _pattern(word: str) -> str:
    """Finds `word` at the start of a word in a text that may be in an old code page: a letter that
    is not ASCII, or that has a Turkish twin, may read as "?" there, or as two of them from UTF-8.
    Never both in one text: with `{1,2}` a run of "?" would take a time without end."""
    ways = []
    for lost in (r"\?", r"\?{2}"):
        letters = ((c, re.escape(_plain(c))) for c in word)
        ways.append("".join(f"(?:{p}|{lost})" if p == "i" or c > "\x7f" else p for c, p in letters))
    return rf"(?<![^\W\d_])(?:{'|'.join(ways)})"


def _readings(text: str) -> Iterator[str]:
    """`text`, and what it may be when a program wrote it in another code page than Latin 1."""
    yield text
    yield re.sub(r"[^\x00-\x7f]", "?", text)
    with contextlib.suppress(UnicodeEncodeError):  # it has other letters: it was read right
        raw = b"".join(c.encode("latin-1" if c <= "\xff" else "cp1252") for c in text)
        for page in CODE_PAGES:
            yield raw.decode(page, "replace")


def _says(text: str, name: re.Pattern[str]) -> bool:
    """Whether `name` is in `text`. A run of unreadable letters alone is no name: else every title
    in another alphabet would be one."""
    readings = (_plain(t) for line in text.split("\n") for t in _readings(line))
    return any(re.search(r"\w", m[0]) for t in readings for m in name.finditer(t))


def _parts(value: str) -> set[str]:
    """A name or keyword for comparing: all of it, and each part of a tree or a list."""
    parts = (value, *re.split(r"[|/;]", value))
    return {_alike(p.strip()) for p in parts if p.strip(" -")}  # "---": a camera's empty name


def _names_one(value: str, names: set[str]) -> bool:
    """Whether `value` is, or lists, one of `names`. A letter of an old code page reads as "?"."""
    looks = [re.escape(p).replace(r"\?", ".") for p in _parts(value)]
    return any(re.fullmatch(look, name) for look in looks for name in names)


def _own_names(own: Own) -> set[str]:
    """The names of people that the file's own tags give."""
    names: set[str] = set()
    for key, tag in (own.tags | own.inner).items():
        for v in tag.values:
            if NAMES.fullmatch(key.split(":")[1]):
                names |= _parts(v)
            elif tag.block in ("XMP", "IPTC") or ":XP" in key:  # a tree of keywords: People/Ayşe
                root, people = (*re.split(r"[|/]", v, maxsplit=1), "")[:2]
                names |= _parts(people) if root.strip().casefold() == "people" else set()
    return names


def _merge_keywords(tags: dict[str, Any], own: Tags) -> None:
    """The file's own keywords first, then ours, in all four lists (Immich reads only the first
    list it finds)."""
    iptc, subject, trees, paths = (own[k].values if k in own else [] for k in LISTS)
    short = [_truncate(k, IPTC_KEYWORD_BYTES) for k in subject]
    plain = _unique(subject, (k for k in iptc if k not in short))
    levels = {p for t in trees for p in t.split("|")} | {p for t in paths for p in t.split("/")}
    flat = [_tag(k) for k in plain if k not in levels]
    lists = {
        "IPTC:Keywords": (iptc, short),
        "XMP-dc:Subject": (plain,),
        "XMP-lr:HierarchicalSubject": (
            trees, ("|".join(_tag(p) for p in t.split("/")) for t in paths), flat,
        ),
        "XMP-digiKam:TagsList": (
            paths, ("/".join(_tag(p) for p in t.split("|")) for t in trees), flat,
        ),
    }  # fmt: skip
    for key, parts in lists.items():
        tags[key] = _unique(*parts, tags[key])


def _ours(
    photo: Photo, faces: Sequence[Face], own: Tags, *, version: str, size: tuple[int, int] | None
) -> dict[str, Any]:
    """What to write into a file with the tags `own`, by the export table of m36."""
    original = photo.original
    assert original is not None
    shown = Photo(date_kind="none", description=photo.description)  # what `build_tags` writes
    if not (date := keeps_date(photo)):
        shown.date_kind, shown.date_text = photo.date_kind, photo.date_text
        shown.date_from, shown.date_to = photo.date_from, photo.date_to
    place = original if (kept := keeps_place(photo)) else photo
    shown.lat, shown.lon = place.lat, place.lon
    if not kept or _same_place(photo):
        shown.place_name = photo.place_name
    tags = build_tags(shown, faces, version=version, size=size)
    if date and original.taken_at and not any(t.topic == "Time" for t in own.values()):
        # unreadable now, or in a tag that goes
        tags["EXIF:DateTimeOriginal"] = original.taken_at.replace("-", ":").replace("T", " ")
    if kept and any(k.endswith(":GPSLatitude") for k in own):
        tags = {k: v for k, v in tags.items() if not k.startswith("GPS:")}
    if PEOPLE in tags and PEOPLE in own:
        tags[PEOPLE] = _unique(own[PEOPLE].values, tags[PEOPLE])
    _merge_keywords(tags, own)
    return tags


def _replaces_text(photo: Photo, own: Tags) -> bool:
    text = photo.description
    return bool(text) and any(own[k].values != [text] for k in CAPTIONS & own.keys())


def _names_place(photo: Photo) -> bool:
    """Whether our name of the place takes the place of the file's own."""
    name = photo.place_name
    return _same_place(photo) and bool(name) and not COORDINATES.match(name or "")


def _removes(photo: Photo, faces: Sequence[Face], own: Own, strip: bool) -> bool:
    """Whether a value of the file has to go."""
    # a date or place that is not the file's own any more: an old one may be where exiftool does
    # not look, so it does not matter whether the file shows one
    if strip or not (keeps_date(photo) and keeps_place(photo)) or _replaces_text(photo, own.tags):
        return True
    found = (own.tags | own.inner).items()
    if faces and any("Region" in k.split(":")[1] for k, _ in found):  # ours replace them
        return True
    return _names_place(photo) and any(  # ours replaces them
        t.topic == "Location" and ":GPS" not in k and any(v.strip(" -0.") for v in t.values)
        for k, t in found
    )


def _kept(
    photo: Photo, faces: Sequence[Face], own: Own, *, strip: bool, same: bool
) -> tuple[Tags, list[str]]:
    """The tags of the file that stay when something has to go, without the values that name
    someone if names go (`strip`), and the structures to copy. `same`: into the file itself."""
    plain, texts = set(SETTINGS), {*LISTS, *CREDITS, "IFD0:XPKeywords"}
    structs: dict[str, set[str]] = {}
    if same:
        plain |= PIXELS
        structs |= REGIONS if not (strip or faces) else {}
    if keeps_date(photo):
        plain |= DATES
    if keeps_place(photo):
        plain |= POSITION
        if not _names_place(photo):
            plain |= PLACES
            structs |= LOCATIONS
    if not _replaces_text(photo, own.tags):
        texts |= TEXTS
    if not strip:
        texts.add(PEOPLE)
    names = _own_names(own) | {p for f in faces for p in _parts(f.name)} if strip else set()
    kept = {k: t for k, t in own.tags.items() if k in plain}
    for key in texts & own.tags.keys():
        tag = own.tags[key]
        windows = key == "IFD0:XPKeywords"  # one text, parted by semicolons
        values = tag.values[0].split(";") if windows else tag.values
        if left := [v for v in values if not _names_one(v, names)]:
            kept[key] = Tag(tag.block, tag.topic, [";".join(left)] if windows else left)
    copied = []
    for struct, fields in structs.items():
        group, name = struct.split(":")
        stem = f"{group}:{name.removesuffix('MP').removesuffix('Info')}"
        inside = {k for k in own.tags if k.startswith(stem)}
        if inside and inside <= fields:
            copied.append(struct)
            kept |= {k: own.tags[k] for k in inside}
    return kept, copied


def _apply(
    src: Path, dst: Path, args: Sequence[str], tags: dict[str, Any], charset: str, orientation: int
) -> Own | None:
    """Write `src` with `args` and `tags` to `dst` and read it back; None unless our mark and the
    `orientation` are there."""
    _put(src, dst, tags, "-q", "-charset", f"iptc={charset}", *args, strict=False)
    if not dst.exists():
        return None
    docs = _documents(_exiftool("-u", *READ_ALL, str(dst), strict=False))
    if not docs:
        return None
    after = Own(*_tags(docs[-1]))
    mark, turned = after.tags.get("XMP-xmp:CreatorTool"), after.tags.get("IFD0:Orientation")
    if mark is None or mark.values != [tags["XMP-xmp:CreatorTool"]]:
        return None
    found = turned.values[0] if turned else ""
    is_right = (ORIENTATIONS.index(found) + 1 if found in ORIENTATIONS else 1) == orientation
    return after if is_right else None


def _edit(
    src: Path, dst: Path, own: Own, tags: dict[str, Any], *, orientation: int, turn: bool
) -> bool:
    """Add `tags` to the file, which keeps all it has. `turn`: the orientation tag changes."""
    args = []
    if any(t.block == "IPTC" for t in own.tags.values()):
        # a file's IPTC text has one charset: the rest of it moves to UTF-8 with our keywords
        args += ["-tagsfromfile", "@", "-IPTC:all"]
        args += [f"--{k}" for k in tags if k.startswith("IPTC:")]
    if turn:
        tags = tags | {"IFD0:Orientation": ORIENTATIONS[orientation - 1]}
        # a TIFF's IFD1 is its second page, a JPEG's is the thumbnail
        others = ("XMP-tiff:Orientation", *([] if src.suffix == ".tif" else ["IFD1:Orientation"]))
        args += [f"-{k}=" for k in others if k in own.tags]
    return _apply(src, dst, args, tags, own.charset, orientation) is not None


def _page(key: str) -> str:
    return re.sub(r"^IFD\d+:", "IFD:", key)


def _rebuild(
    src: Path,
    dst: Path,
    photo: Photo,
    faces: Sequence[Face],
    own: Own,
    *,
    version: str,
    size: tuple[int, int] | None,
    strip: bool,
    orientation: int = 1,
    carry: Path | None = None,
) -> bool:
    """Write the picture of `src` with new metadata: our tags and what is `_kept` of the file's
    own (`own`). `carry`: that file, when `src` is a picture made from it."""
    kept, copied = _kept(photo, faces, own, strip=strip, same=carry is None)
    faces = [] if strip else faces
    tags = _ours(photo, faces, kept, version=version, size=size)
    # only a text that lost something is written: one in an old code page reads as "?"
    tags = {k: t.values for k, t in kept.items() if t.values != own.tags[k].values} | tags
    if carry is None:
        tags["IFD0:Orientation"] = ORIENTATIONS[orientation - 1]
    fields = {k for f in (REGIONS | LOCATIONS).values() for k in f}
    copied += [k for k in kept if k not in tags and k not in fields]
    args = ["-tagsfromfile", str(carry or src), *(f"-{k}" for k in copied)] if copied else []
    bare = dst.with_name(f"bare{src.suffix}")
    try:
        if carry is None and src.suffix == ".tif":  # "-all=" leaves the tags of its pages
            old = [k for k in own.tags if (page := _page(k)) != k and page not in STORAGE]
            args = ["-all=", *(f"-{k}=" for k in old if k not in kept), "-tagsfromfile", str(src)]
            args += ["-ICC_Profile", *(f"-{k}" for k in copied)]
        elif carry is None:
            _bare(src, bare)
        target = bare if bare.exists() else src
        after = _apply(target, dst, args, tags, own.charset, orientation)
    finally:
        bare.unlink(missing_ok=True)
    if after is None or after.inner:
        return False
    ours = {
        k.replace("EXIF:Image", "IFD0:Image").replace("EXIF:Date", "ExifIFD:Date") for k in tags
    }
    ours |= {*kept, *SETTINGS, *ADDED, *(REGIONS[REGION_INFO] if faces else ())}
    ours |= PIXELS if carry else set()  # libvips notes the size of the new picture
    left = [
        k
        for k in after.tags.keys() - ours
        if k.split(":")[0] not in STORAGE_GROUPS and _page(k) not in STORAGE
    ]
    if left:
        log.warning("photo %s: not removed: %s", photo.id, ", ".join(sorted(left)[:9]))
    return not left


def _write_carried(
    src: Path,
    dst: Path,
    photo: Photo,
    faces: Sequence[Face],
    version: str,
    size: tuple[int, int] | None,
    carry: Path,
    strip: bool,
) -> None:
    def write_(own: Own) -> bool:
        return _rebuild(
            src, dst, photo, faces, own, version=version, size=size, strip=strip, carry=carry
        )

    try:
        if write_(_read(carry)):
            return
    except MetadataError as e:
        log.warning("photo %s: %s", photo.id, e)
    dst.unlink(missing_ok=True)
    log.warning("photo %s: the tags of its file could not be carried over", photo.id)
    try:
        if write_(Own({}, {})):
            return
        raise MetadataError("exiftool: tags refused")
    except MetadataError:
        dst.unlink(missing_ok=True)  # never leave a half-tagged file to be exported
        raise


def write_original(
    src: Path,
    dst: Path,
    photo: Photo,
    faces: Sequence[Face] = (),
    *,
    version: str = "dev",
    strip_faces: bool = False,
) -> Path:
    """Copy the file a disc photo came as to `dst` (must not exist) with the changes the user made
    to its tags; the picture data stays as it is. `faces` are boxes on the picture as shown;
    `strip_faces` leaves them out and removes the names that came with the file. Returns the file
    written: a PNG of the picture instead of `dst` when the file takes no tags at all."""
    src, dst = src.resolve(), dst.resolve()
    if (original := photo.original) is None:
        raise MetadataError("no original")
    if dst.exists():
        raise MetadataError("destination exists")
    tag = compose(original.orientation, photo.rotation or 0)
    stored = [Face(f.name, stored_box(f.box, tag)) for f in faces]
    try:
        own = _read(src)
        size = (original.width, original.height)
        if not _removes(photo, stored, own, strip_faces):
            tags = _ours(photo, stored, own.tags, version=version, size=size)
            if _edit(src, dst, own, tags, orientation=tag, turn=bool(photo.rotation)):
                return dst
            dst.unlink(missing_ok=True)  # a broken tag block is refused: build a new one
        if _rebuild(
            src, dst, photo, stored, own,
            version=version, size=size, strip=strip_faces, orientation=tag,
        ):  # fmt: skip
            return dst
        dst.unlink(missing_ok=True)
    except MetadataError as e:
        log.warning("photo %s: %s", photo.id, e)
        dst.unlink(missing_ok=True)
    log.warning("photo %s: its file takes no tags, a PNG is sent instead", photo.id)
    out, plain = dst.with_suffix(".png"), dst.with_name("upright.png")
    try:
        img = imaging.open_master(src, access="random")
        (img.rot(f"d{photo.rotation}") if photo.rotation else img).pngsave(str(plain), keep="none")
        write(plain, out, photo, faces, version=version, carry=src, strip_faces=strip_faces)
    except (JobError, pyvips.Error) as e:
        raise MetadataError("no picture") from e
    finally:
        plain.unlink(missing_ok=True)
    return out


# --- videos (m37) --------------------------------------------------------------------------

VIDEO = ("-api", "largefilesupport=1")  # over 4 GB
# without -ee, which reads what lies between the pictures; a position as a signed number
# text that is not UTF-8 comes as Latin 1, as exiftool itself reads that of an AVI: `_readings`
LATIN = "Filter=s/^/=/; utf8::encode($_) unless utf8::decode(my $t = $_)"
READ_VIDEO = (
    *VIDEO, *(LATIN if a == READ[1] else a for a in READ_ALL if a != "-ee"), "-c", "%+.7f",
)  # fmt: skip
VIDEO_CAPTIONS = {"XMP-dc:Description"} | _keys("""
    ItemList Description Comment
    Keys Description Comment
    UserData Description Comment
""")
# what comes along into a new container when something else of the file has to go
VIDEO_CAMERA = {f"{g}:{n}" for g in ("ItemList", "Keys", "UserData")
                for n in ("Make", "Model", "Software")}  # fmt: skip
VIDEO_TEXTS = {f"{g}:{n}" for g in ("ItemList", "Keys", "UserData")
               for n in ("Title", "Artist", "Author", "Copyright")}  # fmt: skip
VIDEO_DATES = ("CreateDate", "ModifyDate", "TrackCreateDate", "MediaCreateDate")
POSITIONS = {"GPSCoordinates", "GPSLatitude", "LocationInformation", "Location"}
CREDIT = re.compile(r"\w*(Artist|Author|Copyright|Director|Producer|Performer|Composer|Writer)s?")
# what the muxer itself writes into a video made anew
MUXER = {"ItemList:Encoder", "UserData:SoftwareVersion", "XMP-x:XMPToolkit"}
HANDLERS = {"VideoHandler", "SoundHandler", "DataHandler"}
YEAR = re.compile(r"\b(1[89]|20)\d\d")
NO_DATE = "0000:00:00 00:00:00"


def video_seconds(path: Path) -> float:
    """What exiftool may take to read or copy a video."""
    return exiftool.SECONDS + path.stat().st_size / 5e6


def read_video(path: Path, *args: str) -> Tags:
    """The tags of a video or its sidecar."""
    out = _exiftool(*READ_VIDEO, *args, str(path), strict=False, seconds=video_seconds(path))
    docs = _documents(out)
    if not docs:
        raise MetadataError("exiftool: no answer")
    return _tags(docs[0])[0]


def read_piece(path: Path) -> list[Tags]:
    """The tags of a short piece of a video, and those inside its picture stream. No answer is an
    error: the caller must know that nobody looked."""
    docs = _documents(_exiftool(*READ_ALL, str(path)))
    if len(docs) != 1 or not any(tags := _tags(docs[0])):
        raise MetadataError("exiftool: nothing read")
    return list(tags)


def takes_back(photo: Photo, *, strip: bool) -> bool:
    """Whether a date, place or name that a disc photo's file may have is not to go out."""
    return strip or not (keeps_date(photo) and keeps_place(photo))


TEXT_LIMIT = 100_000  # characters of a file's tags that are searched for names


def holds_back(photo: Photo, own: Tags, people: Iterable[str], *, strip: bool) -> bool:
    """Whether a video with the tags `own` has something that `takes_back` is about. A date that was
    only corrected does not count: the sidecar has the right one. `people`: whom the user named."""
    undated = photo.date_kind == "none" and not keeps_date(photo)
    if strip and _own_names(Own(own, {})):
        return True  # before anything is searched: a hostile file may name thousands
    names = {w for n in people for w in _words(n)} if strip else set()
    named = [re.compile(_pattern(n)) for n in names]
    if named and sum(len(v) for t in own.values() for v in t.values) > TEXT_LIMIT:
        return True  # not searched: that would take minutes
    for key, tag in own.items():
        name, text = key.split(":")[1], "\n".join(tag.values)
        if undated and (tag.topic == "Time" or name in ("Year", "Period")) and YEAR.search(text):
            return True
        if text.strip(" -0.:Z\n") and (
            (not keeps_place(photo) and (tag.topic == "Location" or name in POSITIONS))
            or (
                strip and (tag.topic == "Author" or NAMES.fullmatch(name) or CREDIT.fullmatch(name))
            )
            or (name not in ("Make", "Model") and any(_says(text, n) for n in named))
        ):
            return True
    return False


def came_through(found: Tags, ours: Iterable[str] = (), date: str = NO_DATE) -> list[str]:
    """What a video made anew without texts, which has the tags `found`, has beside `ours`."""
    ours, left = MUXER | set(ours), []
    for key, tag in found.items():
        group, name = key.split(":")
        if not re.fullmatch(r"QuickTime|Track\d+", group):
            fine = key in ours
        elif name == "HandlerDescription":
            fine = HANDLERS.issuperset(tag.values)
        else:  # else how the streams lie in it
            fine = tag.topic != "Time" or {NO_DATE, date}.issuperset(tag.values)
        left += [] if fine else [key]
    return left


def video_loses(photo: Photo, own: Tags, *, strip: bool) -> bool:
    """`_removes` for an MP4 or MOV with the tags `own`: whether a value of the file has to go. One
    that the file never had is only added."""
    assert photo.original is not None
    dated = photo.original.taken_at or any(
        v.strip(" 0:") for t in own.values() if t.topic == "Time" for v in t.values
    )
    placed = photo.original.lat is not None or any(k.split(":")[1] in POSITIONS for k in own)
    text = photo.description
    return (
        strip
        or (bool(dated) and not keeps_date(photo))
        or (placed and not keeps_place(photo))
        or (bool(text) and any(own[k].values != [text] for k in VIDEO_CAPTIONS & own.keys()))
    )


def video_tags(
    photo: Photo, names: Sequence[str], own: Tags | None = None, *, version: str = "dev"
) -> dict[str, Any]:
    """The exiftool tags for a video that has the tags `own`: XMP, which is all a sidecar takes, and
    QuickTime's own. No face regions: those belong to one still picture."""
    own = own or {}
    nowhere = [Face(n, (0, 0, 0, 0)) for n in names]
    found = _ours(photo, nowhere, own, version=version, size=(1, 1))
    tags = {k: v for k, v in found.items() if k.startswith("XMP-") and k != REGION_INFO}
    if text := photo.description:
        tags["XMP-dc:Description"] = tags["ItemList:Description"] = text
    keywords = own["Keys:Keywords"].values[0].split(", ") if "Keys:Keywords" in own else []
    tags["Keys:Keywords"] = _unique(keywords, tags["XMP-dc:Subject"])
    if date := found.get("EXIF:DateTimeOriginal"):
        tags["XMP-exif:DateTimeOriginal"] = date
        # with a zone, or exiftool adds this machine's; UTC like every other date we send
        tags["Keys:CreationDate"] = f"{date}+00:00"
        if 1904 < int(date[:4]) < 2040:  # it counts seconds from 1904, in 32 bits
            tags |= {f"QuickTime:{name}": date for name in VIDEO_DATES}
    if "GPS:GPSLatitude" in found and not any(
        keeps_place(photo) and k.split(":")[1] in POSITIONS for k in own
    ):
        lat, lon = (
            found[f"GPS:GPS{name}"] * (1 if found[f"GPS:GPS{name}Ref"] == plus else -1)
            for name, plus in (("Latitude", "N"), ("Longitude", "E"))
        )
        tags |= {"XMP-exif:GPSLatitude": f"{lat:.7f}", "XMP-exif:GPSLongitude": f"{lon:.7f}"}
        tags["Keys:GPSCoordinates"] = f"{lat:.7f}, {lon:.7f}"
    return dict(_clean(tags))


def write_video(
    src: Path,
    dst: Path,
    photo: Photo,
    names: Sequence[str],
    own: Tags | None = None,
    *,
    version: str = "dev",
    carry: Path | None = None,
    strip: bool = False,
    bare: bool = False,
) -> bool:
    """Copy the MP4 or MOV `src` to `dst` with the video's tags. `own`: the tags it has; with
    `carry` those of that file, from which `src` was made anew to lose something: its camera and its
    texts come along, without the texts if `strip`. `bare`: `src` was made
    without any text. False when exiftool does not write into such a
    file; MetadataError when a tag is not there afterwards, or one that has to go."""
    own, args, kept = own or {}, list(VIDEO), set()
    if carry is None:
        tags = video_tags(photo, names, own, version=version)
    else:
        kept = (VIDEO_CAMERA | (set() if strip else VIDEO_TEXTS)) & own.keys()
        lists = {} if strip else {k: own[k] for k in (*LISTS, PEOPLE, "Keys:Keywords") if k in own}
        tags = video_tags(photo, names, lists, version=version)
        if kept:  # without a name it would copy them all
            args += ["-tagsfromfile", str(carry), *(f"-{k}" for k in sorted(kept))]
    _put(src, dst, tags, *args, strict=False, seconds=video_seconds(src))
    if not dst.is_file():
        return False
    found = read_video(dst)
    _check(tags, found)
    if bare and (
        left := came_through(found, tags.keys() | kept, tags.get("QuickTime:CreateDate", NO_DATE))
    ):
        raise MetadataError(f"not removed: {', '.join(sorted(left)[:9])}")
    return True


def write_sidecar(dst: Path, photo: Photo, names: Sequence[str], *, version: str = "dev") -> None:
    """The video's tags as an XMP file, for a format that takes none."""
    tags = video_tags(photo, names, version=version)
    tags = {k: v for k, v in tags.items() if k.startswith("XMP-")}
    _put(None, dst, tags, strict=False)
    if not dst.is_file():
        raise MetadataError("exiftool: no sidecar")
    _check(tags, read_video(dst))


def _check(tags: dict[str, Any], found: Tags) -> None:
    """Raise unless all `tags` are in `found`: exiftool says nothing of what it drops."""
    for key, value in tags.items():
        group, name = key.split(":")
        if group == "QuickTime":  # each track has its own
            there = [
                t.values
                for k, t in found.items()
                if re.fullmatch(rf"(QuickTime|Track\d+):{name}", k)
            ]
            there = [v for v in there if v != [value]] or there[:1]
        else:
            there = [found[key].values] if key in found else []
        want = [str(v) for v in _list(value)]
        if key == "Keys:Keywords":  # one text
            want = [", ".join(want)]
        if "GPS" in name:
            want, there = _numbers(want), [_numbers(v) for v in there]
        if there != [want]:
            raise MetadataError(f"exiftool: {key} was not written")


def _numbers(values: list[str]) -> list[str]:
    return [f"{float(n):.5f}" for v in values for n in v.split(",")]
