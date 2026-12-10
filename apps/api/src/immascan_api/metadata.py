"""Write a photo's metadata into an exported file with exiftool (GPL: run as a subprocess only).

`build_tags` maps a photo to exiftool tags; `write` copies `src` to `dst` with them applied.
Tags travel in a JSON import file (`-j=`), not on the command line: it carries newlines and
structures (face regions) without escaping, and no value ever reaches a shell.
"""

import base64
import contextlib
import json
import re
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from immascan_api import dates
from immascan_api.models import Photo

IPTC_CAPTION_BYTES = 2000  # IPTC:Caption-Abstract cannot hold more
IPTC_KEYWORD_BYTES = 64  # and IPTC:Keywords holds 64 bytes per keyword
COORDINATES = re.compile(r"^-?\d+(\.\d+)?, ?-?\d+(\.\d+)?$")  # a place named by the map picker


class MetadataError(Exception):
    pass


@dataclass(frozen=True)
class Face:
    """A named face: `box` is the normalised (x, y, w, h) of its top-left corner and size."""

    name: str
    box: tuple[float, float, float, float]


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
) -> dict[str, Any]:
    """exiftool tags for `photo`; `size` (pixels) is needed when `faces` is not empty."""
    tags: dict[str, Any] = {"XMP-xmp:CreatorTool": f"ImmaScan v{version}"}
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
        if size is None:
            raise ValueError("size is required to write face regions")
        tags["XMP-mwg-rs:RegionInfo"] = {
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
    return tags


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


def _exiftool(*args: str) -> str:
    try:
        r = subprocess.run(
            ["exiftool", "-charset", "filename=utf8", "-charset", "exif=utf8", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise MetadataError(f"exiftool: {type(e).__name__}") from e
    # exiftool exits 0 on warnings, e.g. a tag it refused to write; here that means lost data
    problems = [
        ln for ln in (r.stdout + r.stderr).splitlines() if ln.startswith(("Warning", "Error"))
    ]
    problems = [p for p in problems if "[minor]" not in p]
    if r.returncode or problems:
        raise MetadataError("exiftool: " + "; ".join(problems or [f"exit {r.returncode}"])[:300])
    return r.stdout


def write(
    src: Path,
    dst: Path,
    photo: Photo,
    faces: Sequence[Face] = (),
    *,
    version: str = "dev",
) -> None:
    """Copy `src` to `dst` (must not exist) with the photo's metadata; `src` is untouched."""
    src, dst = src.resolve(), dst.resolve()
    if dst.exists():
        raise MetadataError("destination exists")
    size = None
    if faces:
        out = json.loads(_exiftool("-json", "-ImageWidth", "-ImageHeight", str(src)))[0]
        size = (int(out["ImageWidth"]), int(out["ImageHeight"]))
    tags = build_tags(photo, faces, version=version, size=size)
    with tempfile.TemporaryDirectory() as tmp:
        spec = Path(tmp) / "tags.json"
        spec.write_text(json.dumps([{"SourceFile": "*", **_literal(tags)}]), encoding="utf-8")
        try:
            _exiftool("-charset", "iptc=utf8", f"-json={spec}", "-o", str(dst), str(src))
            if not dst.is_file():  # e.g. "0 image files created" without an error line
                raise MetadataError("exiftool: no output file")
        except MetadataError:
            with contextlib.suppress(OSError):
                dst.unlink()  # never leave a half-tagged file to be exported
            raise
