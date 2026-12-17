import json
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from immascan_api import metadata
from immascan_api.metadata import Face, MetadataError, build_tags
from immascan_api.models import Photo

needs_exiftool = pytest.mark.skipif(
    shutil.which("exiftool") is None, reason="exiftool not installed here (the image has it)"
)


def photo(**kw: object) -> Photo:
    return Photo(**({"date_kind": "none"} | kw))


def test_no_metadata_still_marks_the_creator() -> None:
    tags = build_tags(photo(), version="1.2.3")
    assert tags["XMP-xmp:CreatorTool"] == "ImmaScan v1.2.3"
    assert tags["IPTC:Keywords"] == ["ImmaScan"]
    assert not {k for k in tags if k.startswith(("GPS", "EXIF", "XMP-photoshop", "XMP-iptc"))}


def test_exact_date_is_exif_and_xmp() -> None:
    tags = build_tags(photo(date_kind="exact", date_from="1975-06-12", date_to="1975-06-12"))
    assert tags["EXIF:DateTimeOriginal"] == "1975:06:12 12:00:00"
    assert tags["XMP-photoshop:DateCreated"] == tags["XMP-dc:Date"] == "1975:06:12"
    assert tags["IPTC:Keywords"] == ["ImmaScan"]


@pytest.mark.parametrize(
    ("kind", "a", "b", "partial"),
    [
        ("month", "1975-06-01", "1975-06-30", "1975:06"),
        ("year", "1975-01-01", "1975-12-31", "1975"),
    ],
)
def test_month_and_year_are_partial_xmp_dates_never_exif(
    kind: str, a: str, b: str, partial: str
) -> None:
    tags = build_tags(photo(date_kind=kind, date_from=a, date_to=b))
    assert tags["XMP-photoshop:DateCreated"] == partial
    assert "EXIF:DateTimeOriginal" not in tags


@pytest.mark.parametrize(
    ("kind", "a", "b", "text"),
    [
        ("decade", "1970-01-01", "1979-12-31", "1970s"),
        ("season", "1974-12-01", "1975-02-28", "winter 1975"),
        ("range", "1970-01-01", "1975-12-31", "1970-01-01/1975-12-31"),
    ],
)
def test_fuzzy_dates_become_a_keyword_only(kind: str, a: str, b: str, text: str) -> None:
    tags = build_tags(photo(date_kind=kind, date_from=a, date_to=b))
    assert tags["IPTC:Keywords"] == ["ImmaScan", text]
    assert not {k for k in tags if "Date" in k}


def test_place_gps_signs_and_names() -> None:
    tags = build_tags(
        photo(lat=-33.9, lon=-70.6, place_name="Santiago, Santiago Metropolitan, Chile")
    )
    assert (tags["GPS:GPSLatitude"], tags["GPS:GPSLatitudeRef"]) == (33.9, "S")
    assert (tags["GPS:GPSLongitude"], tags["GPS:GPSLongitudeRef"]) == (70.6, "W")
    assert tags["XMP-photoshop:City"] == "Santiago" and tags["XMP-photoshop:Country"] == "Chile"
    assert tags["XMP-iptcCore:Location"] == "Santiago, Santiago Metropolitan, Chile"
    n = build_tags(photo(lat=40.0, lon=29.0, place_name="Bursa, Turkey"))
    assert (n["GPS:GPSLatitudeRef"], n["GPS:GPSLongitudeRef"]) == ("N", "E")


def test_a_coordinate_name_or_a_single_word_gets_no_city_country() -> None:
    coords = build_tags(photo(lat=40.18, lon=29.06, place_name="40.18000, 29.06000"))
    assert "XMP-iptcCore:Location" not in coords and "GPS:GPSLatitude" in coords
    home = build_tags(photo(lat=1.0, lon=2.0, place_name="Grandma's house"))
    assert home["XMP-iptcCore:Location"] == "Grandma's house" and "XMP-photoshop:City" not in home


def test_every_keyword_reaches_all_three_tag_lists_with_or_without_people() -> None:
    # Immich uses only the first of TagsList, HierarchicalSubject, Keywords that exists
    fuzzy = {"date_kind": "range", "date_from": "1970-01-01", "date_to": "1975-12-31"}
    for faces, size in [([], None), ([Face("Ayşe", (0, 0, 0.1, 0.1))], (10, 10))]:
        tags = build_tags(photo(**fuzzy), faces, size=size)
        assert tags["XMP-digiKam:TagsList"][:2] == ["ImmaScan", "1970-01-01 1975-12-31"]
        assert tags["XMP-lr:HierarchicalSubject"][:2] == ["ImmaScan", "1970-01-01 1975-12-31"]
        assert tags["IPTC:Keywords"][:2] == ["ImmaScan", "1970-01-01/1975-12-31"]
        assert tags["XMP-dc:Subject"][:2] == ["ImmaScan", "1970-01-01/1975-12-31"]


def test_iptc_keywords_are_cut_to_64_bytes_but_xmp_keeps_the_name() -> None:
    name = "Ş" * 60  # 120 bytes
    tags = build_tags(photo(), [Face(name, (0, 0, 0.1, 0.1))], size=(10, 10))
    assert all(len(k.encode()) <= 64 for k in tags["IPTC:Keywords"])
    assert tags["XMP-dc:Subject"][-1] == name and tags["XMP-iptcExt:PersonInImage"] == [name]


def test_circa_date_becomes_a_circa_keyword() -> None:
    p = photo(date_kind="range", date_from="1973-01-01", date_to="1977-12-31", date_text="~1975")
    tags = build_tags(p)
    assert tags["IPTC:Keywords"] == ["ImmaScan", "circa 1975"]
    assert tags["XMP-digiKam:TagsList"] == ["ImmaScan", "circa 1975"]


def test_literal_text_is_never_decoded_by_exiftool() -> None:
    assert metadata._literal("plain") == "plain"
    enc = metadata._literal({"a": ["base64:SGVsbG8="]})
    assert enc == {"a": ["base64:YmFzZTY0OlNHVnNiRzg9"]}  # exiftool decodes it to the original


def test_city_and_country_only_for_two_or_three_part_names() -> None:
    long = build_tags(photo(place_name="Ulu Camii, Osmangazi, Bursa, Türkiye"))
    assert "XMP-photoshop:City" not in long and "XMP-iptcCore:Location" in long


def test_description_everywhere_and_iptc_is_cut_on_a_character_boundary() -> None:
    tags = build_tags(photo(description="Piknik\nçay"))
    assert tags["XMP-dc:Description"] == tags["EXIF:ImageDescription"] == "Piknik\nçay"
    long = build_tags(photo(description="ş" * 3000))
    assert len(long["IPTC:Caption-Abstract"].encode()) <= 2000
    assert long["XMP-dc:Description"] == "ş" * 3000


def test_people_become_keywords_hierarchies_and_centred_regions() -> None:
    faces = [Face("Ayşe", (0.1, 0.2, 0.2, 0.4)), Face("Ali | Can/Bey", (0.5, 0.5, 0.1, 0.1))]
    tags = build_tags(photo(), faces, size=(600, 400))
    assert tags["IPTC:Keywords"] == ["ImmaScan", "Ayşe", "Ali | Can/Bey"]
    assert tags["XMP-lr:HierarchicalSubject"] == ["ImmaScan", "People|Ayşe", "People|Ali   Can Bey"]
    assert tags["XMP-digiKam:TagsList"] == ["ImmaScan", "People/Ayşe", "People/Ali   Can Bey"]
    assert tags["XMP-iptcExt:PersonInImage"] == ["Ayşe", "Ali | Can/Bey"]
    info = tags["XMP-mwg-rs:RegionInfo"]
    assert info["AppliedToDimensions"] == {"W": 600, "H": 400, "Unit": "pixel"}
    first = info["RegionList"][0]
    assert first["Area"] == {"X": 0.2, "Y": 0.4, "W": 0.2, "H": 0.4, "Unit": "normalized"}
    assert (first["Name"], first["Type"]) == ("Ayşe", "Face")
    with pytest.raises(ValueError, match="size"):
        build_tags(photo(), faces)


FAKE = """#!/bin/sh
# records its arguments and the tag file; "-o DST SRC" copies like exiftool
# FAKE_MODE: ok | warn | fail | silent
printf '%s\\n' "$@" > "$FAKE_LOG"
for a in "$@"; do case "$a" in -json=*) cp "${a#-json=}" "$FAKE_LOG.json";; esac; done
case "$FAKE_MODE" in
  warn) echo "Warning: Tag 'X' is not defined"; exit 0;;
  fail) echo "Error: File not found" >&2; exit 1;;
  silent) exit 0;;
esac
for a in "$@"; do last="$a"; done
while [ $# -gt 1 ]; do
  if [ "$1" = "-o" ]; then cp "$last" "$2"; fi
  shift
done
"""


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    script = bin_ / "exiftool"
    script.write_text(FAKE)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_}:/usr/bin:/bin")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "args.txt"))
    return tmp_path


def test_write_runs_exiftool_without_a_shell_and_keeps_src(
    fake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = fake / "a b; rm -rf.jpg", fake / "out.jpg"
    src.write_bytes(b"jpeg")
    monkeypatch.setenv("FAKE_MODE", "ok")
    metadata.write(src, dst, photo(description="x"), version="9")
    assert dst.read_bytes() == b"jpeg" and src.read_bytes() == b"jpeg"
    args = (fake / "args.txt").read_text().splitlines()
    assert args[-3:-1] == ["-o", str(dst)] and args[-1] == str(src)  # one argv entry per path
    tags = json.loads((fake / "args.txt.json").read_text())[0]
    assert tags["SourceFile"] == "*" and tags["XMP-dc:Description"] == "x"
    assert tags["XMP-xmp:CreatorTool"] == "ImmaScan v9"


def test_write_refuses_to_overwrite(fake: Path) -> None:
    src, dst = fake / "a.jpg", fake / "b.jpg"
    src.write_bytes(b"1")
    dst.write_bytes(b"2")
    with pytest.raises(MetadataError, match="exists"):
        metadata.write(src, dst, photo())
    assert dst.read_bytes() == b"2"


@pytest.mark.parametrize("mode", ["warn", "fail"])
def test_a_warning_or_failure_is_an_error_and_leaves_no_file(
    fake: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    src, dst = fake / "a.jpg", fake / "b.jpg"
    src.write_bytes(b"1")
    monkeypatch.setenv("FAKE_MODE", mode)
    with pytest.raises(MetadataError, match="exiftool"):
        metadata.write(src, dst, photo())
    assert not dst.exists()


def test_no_output_file_is_an_error(fake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = fake / "a.jpg"
    src.write_bytes(b"1")
    monkeypatch.setenv("FAKE_MODE", "silent")  # exits 0 and writes nothing
    with pytest.raises(MetadataError, match="no output"):
        metadata.write(src, fake / "b.jpg", photo())


def test_missing_exiftool_is_a_clear_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    src = tmp_path / "a.jpg"
    src.write_bytes(b"1")
    with pytest.raises(MetadataError, match="FileNotFoundError"):
        metadata.write(src, tmp_path / "b.jpg", photo())


# ---- real exiftool: round trips (skipped where it is not installed) ------------------------


def read_back(path: Path) -> dict[str, object]:
    out = subprocess.run(
        ["exiftool", "-j", "-n", "-G1", "-struct", "-charset", "exif=utf8", str(path)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )  # fmt: skip
    return dict(json.loads(out.stdout)[0])


@pytest.fixture
def jpeg(tmp_path: Path) -> Path:
    import pyvips

    path = tmp_path / "in.jpg"
    pyvips.Image.black(60, 40).write_to_file(str(path))
    return path


@needs_exiftool
def test_round_trip_everything(jpeg: Path, tmp_path: Path) -> None:
    p = photo(
        date_kind="exact", date_from="1975-06-12", date_to="1975-06-12", lat=-33.9, lon=-70.6,
        place_name="Santiago, Región Metropolitana, Chile", description="Piknik\nçay, şeker",
    )  # fmt: skip
    faces = [Face("Ayşe", (0.1, 0.2, 0.2, 0.4)), Face("Ali, Can", (0.5, 0.5, 0.1, 0.1))]
    dst = tmp_path / "out.jpg"
    metadata.write(jpeg, dst, p, faces, version="1.2.3")
    got = read_back(dst)
    assert got["ExifIFD:DateTimeOriginal"] == "1975:06:12 12:00:00"
    assert got["XMP-photoshop:DateCreated"] == "1975:06:12"
    assert got["GPS:GPSLatitude"] == pytest.approx(33.9)  # -n: unsigned degrees plus a ref
    assert (got["GPS:GPSLatitudeRef"], got["GPS:GPSLongitudeRef"]) == ("S", "W")
    assert got["GPS:GPSLongitude"] == pytest.approx(70.6)
    assert got["XMP-photoshop:City"] == "Santiago" and got["XMP-photoshop:Country"] == "Chile"
    assert got["XMP-iptcCore:Location"] == "Santiago, Región Metropolitana, Chile"
    assert got["XMP-dc:Description"] == "Piknik\nçay, şeker"
    assert got["IFD0:ImageDescription"] == "Piknik\nçay, şeker"
    assert got["IPTC:Caption-Abstract"] == "Piknik\nçay, şeker"
    assert got["XMP-xmp:CreatorTool"] == "ImmaScan v1.2.3"
    assert got["IPTC:Keywords"] == ["ImmaScan", "Ayşe", "Ali, Can"]
    assert got["XMP-lr:HierarchicalSubject"] == ["ImmaScan", "People|Ayşe", "People|Ali, Can"]
    assert got["XMP-digiKam:TagsList"] == ["ImmaScan", "People/Ayşe", "People/Ali, Can"]
    assert got["XMP-iptcExt:PersonInImage"] == ["Ayşe", "Ali, Can"]
    info = got["XMP-mwg-rs:RegionInfo"]
    assert isinstance(info, dict)
    assert info["AppliedToDimensions"] == {"W": 60, "H": 40, "Unit": "pixel"}
    area = info["RegionList"][0]["Area"]
    assert [area[k] for k in "XYWH"] == pytest.approx([0.2, 0.4, 0.2, 0.4])
    assert info["RegionList"][1]["Name"] == "Ali, Can"


@needs_exiftool
def test_round_trip_fuzzy_date_and_no_place(jpeg: Path, tmp_path: Path) -> None:
    p = photo(date_kind="decade", date_from="1970-01-01", date_to="1979-12-31")
    dst = tmp_path / "out.jpg"
    metadata.write(jpeg, dst, p)
    got = read_back(dst)
    assert got["IPTC:Keywords"] == ["ImmaScan", "1970s"]
    assert not [k for k in got if k.startswith(("GPS", "ExifIFD:DateTime"))]
    assert not (jpeg.parent / "in.jpg_original").exists()  # the source is never edited in place


@needs_exiftool
def test_a_bad_destination_fails_cleanly(jpeg: Path) -> None:
    with pytest.raises(MetadataError, match="exiftool"):  # exiftool makes missing dirs itself
        metadata.write(jpeg, jpeg / "out.jpg", photo())  # but not below a regular file
    assert jpeg.is_file()


@needs_exiftool
def test_round_trip_long_names_and_base64_looking_text(jpeg: Path, tmp_path: Path) -> None:
    name = "Ş" * 60  # 120 bytes: over the IPTC keyword limit
    p = photo(description="base64:SGVsbG8=")
    dst = tmp_path / "out.jpg"
    metadata.write(jpeg, dst, p, [Face(name, (0.1, 0.1, 0.2, 0.2))])
    got = read_back(dst)
    assert got["XMP-dc:Description"] == got["IFD0:ImageDescription"] == "base64:SGVsbG8="
    assert got["IPTC:Caption-Abstract"] == "base64:SGVsbG8="
    assert got["XMP-dc:Subject"] == ["ImmaScan", name]
    assert got["XMP-iptcExt:PersonInImage"] == [name]
    assert all(len(k.encode()) <= 64 for k in got["IPTC:Keywords"])  # type: ignore[attr-defined]


@needs_exiftool
def test_fuzzy_date_keyword_and_imma_scan_reach_the_tag_list_with_people(
    jpeg: Path, tmp_path: Path
) -> None:
    p = photo(date_kind="season", date_from="1974-12-01", date_to="1975-02-28")
    dst = tmp_path / "out.jpg"
    metadata.write(jpeg, dst, p, [Face("Ayşe", (0.1, 0.1, 0.2, 0.2))])
    got = read_back(dst)
    assert got["XMP-digiKam:TagsList"] == ["ImmaScan", "winter 1975", "People/Ayşe"]
    assert got["XMP-lr:HierarchicalSubject"] == ["ImmaScan", "winter 1975", "People|Ayşe"]


def test_the_master_gets_names_and_orientation_but_no_regions() -> None:
    faces = [Face("Ayşe", (0.1, 0.1, 0.2, 0.2))]
    tags = build_tags(photo(rotation=270), faces, master=True)  # no size needed
    assert tags["XMP-iptcExt:PersonInImage"] == ["Ayşe"]
    assert "XMP-mwg-rs:RegionInfo" not in tags
    assert tags["IFD0:Orientation"] == "Rotate 270 CW"
    assert "IFD0:Orientation" not in build_tags(photo(), faces, size=(10, 10))
