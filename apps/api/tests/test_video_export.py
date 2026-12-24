"""Sending videos (m37): as MP4 or MOV with everything in its tags, or as the original with a
sidecar; complete, checked, and never as the picture that stands for them in ImmaScan."""
# ruff: noqa: F811 (fixtures of test_export)

import contextlib
import http.server
import json
import subprocess
import threading
import time
import tracemalloc
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient
from immascan_api import exports, jobs, metadata, transports, video_export, video_tools
from immascan_api.exports import run_export
from immascan_api.models import (
    Export,
    ExportHash,
    Job,
    JobStatus,
    KnownFile,
    Photo,
    PhotoOriginal,
    Video,
)
from immascan_api.transports import FolderTransport, ImmichTransport, SftpTransport, TransportError
from sftp_server import PASSWORD, SftpServer
from sqlalchemy.orm import Session
from test_export import (  # noqa: F401
    IMMICH,
    FakeImmich,
    add_name,
    add_photo,
    dns,
    folder_target,
    hold_jobs,
    payload,
    root,
    run,
    sftp,
    sftp_cfg,
    slices,
)
from test_video_scan import Clip, add, video
from test_video_tools import wrong_bytes

NAME = "1999-07-04_Kadıköy_İstanbul_Türkiye_001"
TEXT = 'Düğün "1.10"\nİkinci gün 🎉'
PERSON = "Ayşe Işık"
EXACT = {"date_kind": "exact", "date_from": "1999-07-04", "date_to": "1999-07-04"}
PLACE = {"lat": 40.9903123, "lon": -29.0205, "place_name": "Kadıköy, İstanbul, Türkiye"}
FULL = EXACT | PLACE | {"description": TEXT}
CAMERA = {"taken_at": "2004-08-14T15:22:31", "lat": 41.0082, "lon": 28.9784}
KEEP = {
    "date_kind": "exact", "date_from": "2004-08-14", "date_to": "2004-08-14",
    "lat": 41.0082, "lon": 28.9784,
}  # fmt: skip


def ready(
    client: TestClient, data: Path, src: Path, original: dict[str, Any] | None = None, **kw: Any
) -> str:
    pid = add(client, data, src)
    with Session(client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        photo = s.get_one(Photo, pid)
        photo.status = "ready"
        for name, value in (FULL | kw).items():
            setattr(photo, name, value)
        for name, value in (original or {}).items():
            setattr(photo.original, name, value)
    return pid


def tags(path: Path) -> dict[str, Any]:
    out = subprocess.run(
        ["exiftool", "-charset", "exif=utf8", "-j", "-a", "-G1", "-s", "-n", "-ee", str(path)],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    return dict(json.loads(out)[0])


def packets(path: Path, demuxer: str) -> list[str]:
    exe = Path(video_tools.Settings.from_env().ffmpeg_dir) / "ffmpeg"
    args = ["-v", "error", "-f", demuxer, "-i", str(path), "-map", "0:v", "-map", "0:a"]
    args += ["-c", "copy", "-f", "streamhash", "-hash", "md5", "-"]
    return subprocess.run([exe, *args], capture_output=True, text=True, check=True).stdout.split()


def source(client: TestClient, data: Path, pid: str) -> Path:
    with Session(client.app.state.engine) as s:  # type: ignore[attr-defined]
        return data / str(s.get_one(PhotoOriginal, pid).source_path)


def export(client: TestClient) -> Export:
    with Session(client.app.state.engine) as s:  # type: ignore[attr-defined]
        return s.query(Export).order_by(Export.id.desc()).first()  # type: ignore[return-value]


def status(client: TestClient, pid: str) -> str:
    with Session(client.app.state.engine) as s:  # type: ignore[attr-defined]
        return s.get_one(Photo, pid).status


def again(client: TestClient, job: str) -> None:
    """The user's retry."""
    with contextlib.suppress(jobs.JobError):
        run_export(payload(client, job))


def agree(client: TestClient, job: str) -> None:
    """The user's yes to the original of the only video."""
    with Session(client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.get_one(Job, job).status = JobStatus.FAILED
    assert client.post(f"/api/exports/{export(client).id}/retry").status_code == 202
    again(client, job)


def sent(root: Path) -> dict[str, Path]:
    return {p.name: p for p in (root / "inbox").glob("*")}


def nothing_left(data: Path) -> bool:
    return not list((data / "work").glob("export-*"))


def camera_file(clip: Clip, name: str = "camera.mp4") -> Path:
    """What a camera made: a date, a place, its name and names of people."""
    src = clip("h264_aac.mp4")
    out = src.with_name(name)
    exe = Path(video_tools.Settings.from_env().ffmpeg_dir) / "ffmpeg"
    own = {
        "creation_time": "2004-08-14T15:22:31Z", "location": "+41.0082+028.9784/",
        "make": "Canon", "title": "Tatil", "artist": "Fatma Kaya", "comment": "Fatma Kaya burada",
    }  # fmt: skip
    meta = [a for k, v in own.items() for a in ("-metadata", f"{k}={v}")]
    # of the tracks
    meta += ["-metadata:s:v", "title=Fatma dans", "-metadata:s:a", "handler_name=Fatma mikrofon"]
    subprocess.run(
        [exe, "-v", "error", "-i", src, "-c", "copy", *meta, "-movflags", "use_metadata_tags", out],
        check=True,
    )
    return out


# --- what is in the file ---


@pytest.mark.parametrize(
    ("name", "ext"),
    [
        ("dvd_ac3.vob", ".mp4"),
        ("xvid_packed.avi", ".mp4"),
        ("avchd.mts", ".mp4"),
        ("h264_aac.mp4", ".mp4"),
        ("divx3.avi", ".mov"),
        ("dv.dv", ".mov"),
        ("wmv2.wmv", ".wmv"),
    ],
)
def test_everything_is_in_the_file(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, name: str, ext: str
) -> None:
    pid = ready(app_client, data_dir, clip(name))
    add_name(app_client, pid, PERSON)
    # what only a photo has does nothing here
    run(app_client, data_dir, [pid], folder_target(app_client), format="tiff", include_master=True)
    assert export(app_client).error is None
    files, src = sent(root), source(app_client, data_dir, pid)
    out, sidecar = files.pop(f"{NAME}{ext}"), files.pop(f"{NAME}{ext}.xmp", None)
    assert not files
    assert (sidecar is not None) == (ext == ".wmv")
    if sidecar:
        assert out.read_bytes() == src.read_bytes()
    elif name == "h264_aac.mp4":
        assert packets(out, "mov") == packets(src, "mov")
    else:
        p = video_tools.probe(src, video(app_client, pid).container)
        alone = data_dir / "alone"
        video_tools.remux(src, alone, p, video_tools.plan(p))
        assert packets(out, "mov") == packets(alone, "mov")
    found = tags(sidecar or out)
    assert found["XMP-exif:DateTimeOriginal"] == "1999:07:04 12:00:00"
    assert found["XMP-exif:GPSLatitude"] == pytest.approx(40.9903123, abs=1e-6)
    assert found["XMP-exif:GPSLongitude"] == pytest.approx(-29.0205, abs=1e-6)
    assert found["XMP-photoshop:City"] == "Kadıköy"
    assert found["XMP-photoshop:Country"] == "Türkiye"
    assert found["XMP-dc:Description"] == TEXT
    assert found["XMP-iptcExt:PersonInImage"] == PERSON
    assert f"People/{PERSON}" in found["XMP-digiKam:TagsList"]
    assert PERSON in found["XMP-dc:Subject"]
    assert not any("Region" in k for k in found)
    if not sidecar:
        for key in ("QuickTime:CreateDate", "QuickTime:ModifyDate", "Track1:TrackCreateDate",
                    "Track1:MediaCreateDate", "Track2:TrackCreateDate"):  # fmt: skip
            assert found[key] == "1999:07:04 12:00:00"
        assert found["Keys:CreationDate"] == "1999:07:04 12:00:00+00:00"
        lat, lon = map(float, found["Keys:GPSCoordinates"].split()[:2])
        assert (lat, lon) == pytest.approx((40.9903123, -29.0205), abs=1e-6)
        assert found["ItemList:Description"] == TEXT
        assert PERSON in found["Keys:Keywords"]
    assert status(app_client, pid) == "exported"
    assert nothing_left(data_dir) and src.exists()
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert s.query(KnownFile).one().sha256 == s.get_one(PhotoOriginal, pid).sha256
        assert s.query(ExportHash).count() == 0  # of a picture that nobody was sent


def test_a_month_is_no_moment(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    month = {"date_kind": "month", "date_from": "1999-07-01", "date_to": "1999-07-31"}
    pid = ready(app_client, data_dir, clip("divx3.avi"), **month)
    run(app_client, data_dir, [pid], folder_target(app_client))
    [out] = sent(root).values()
    found = tags(out)
    assert found["XMP-photoshop:DateCreated"] == "1999:07"
    assert "XMP-exif:DateTimeOriginal" not in found and "Keys:CreationDate" not in found
    assert found["QuickTime:CreateDate"] == "0000:00:00 00:00:00"


@pytest.mark.parametrize("year", ["1899", "2045"])
def test_a_year_quicktime_cannot_count(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, year: str
) -> None:
    day = f"{year}-07-04"
    pid = ready(app_client, data_dir, clip("divx3.avi"), date_from=day, date_to=day)
    run(app_client, data_dir, [pid], folder_target(app_client))
    assert export(app_client).error is None
    [out] = sent(root).values()
    found = tags(out)
    assert found["XMP-exif:DateTimeOriginal"] == f"{year}:07:04 12:00:00"
    assert found["QuickTime:CreateDate"] == "0000:00:00 00:00:00"


def test_the_date_of_the_camera(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    """Kept while nobody changed it, replaced after a change, gone after clearing."""
    src, target = camera_file(clip), folder_target(app_client)

    def one(**kw: Any) -> dict[str, Any]:
        mine = KEEP | {"place_name": None, "description": None} | kw
        pid = ready(app_client, data_dir, src, CAMERA, **mine)
        run(app_client, data_dir, [pid], target)
        assert export(app_client).error is None
        [out] = sent(root).values()
        found = tags(out)
        assert packets(out, "mov") == packets(src, "mov")
        out.unlink()
        return found

    found = one()
    assert found["QuickTime:CreateDate"] == "2004:08:14 15:22:31"
    assert found["Keys:Make"] == "Canon" and found["Keys:Title"] == "Tatil"
    assert "Lat=41.008" in found["UserData:LocationInformation"]
    found = one(**EXACT)
    assert "2004:08:14" not in str(found)
    assert found["QuickTime:CreateDate"] == found["Track1:TrackCreateDate"] == "1999:07:04 12:00:00"
    assert found["Keys:Make"] == "Canon" and found["Keys:Title"] == "Tatil"
    assert found["XMP-exif:GPSLatitude"] == pytest.approx(41.0082, abs=1e-6)  # the place stays
    found = one(date_kind="none", date_from=None, date_to=None, lat=None, lon=None)
    assert "2004" not in str(found) and "41.00" not in str(found)
    assert found["QuickTime:CreateDate"] == "0000:00:00 00:00:00"


def test_the_time_of_a_camera_goes_into_a_new_container(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    pid = ready(app_client, data_dir, clip("avchd.mts"), CAMERA, **KEEP)
    run(app_client, data_dir, [pid], folder_target(app_client))
    [out] = sent(root).values()
    assert tags(out)["QuickTime:CreateDate"] == "2004:08:14 15:22:31"


@pytest.mark.parametrize("name", ["camera.mp4", "wmv2.wmv"])
def test_without_names(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, name: str
) -> None:
    src = camera_file(clip) if name == "camera.mp4" else clip(name)
    pid = ready(app_client, data_dir, src, CAMERA, **KEEP)
    add_name(app_client, pid, PERSON)
    run(app_client, data_dir, [pid], folder_target(app_client), strip_faces=True)
    files = sent(root)
    assert len(files) == (1 if name == "camera.mp4" else 2)
    for out in files.values():
        raw = out.read_bytes()
        for word in (PERSON, "Işık", "Fatma", "People"):
            assert word.encode() not in raw and word.encode("utf-16-le") not in raw


def test_nothing_of_the_file_comes_through_unseen(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As if ffmpeg left the names of the tracks in the new container."""
    pid = ready(app_client, data_dir, camera_file(clip), CAMERA, **KEEP)
    monkeypatch.setattr(video_tools, "NO_TEXTS", ["-map_metadata:g", "-1"])
    run(app_client, data_dir, [pid], folder_target(app_client), strip_faces=True)
    assert (export(app_client).error, sent(root)) == ("metadata_failed", {})


# --- the original still has what has to go ---

GONE = {"date_kind": "none", "date_from": None, "date_to": None}
OLD = {"taken_at": "2004-08-14T15:22:31", "date_settled": True}


@pytest.mark.parametrize(
    ("changes", "strip"),
    [(GONE, False), (KEEP, True), (KEEP | {"description": "Yaz"}, False), (EXACT, False)],
    ids=["date", "names", "text", "other date"],
)
def test_an_original_that_keeps_something_needs_a_yes(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip,
    changes: dict[str, Any], strip: bool,
) -> None:  # fmt: skip
    pid = ready(app_client, data_dir, clip("camera.wmv"), OLD, **changes)
    job = run(app_client, data_dir, [pid], folder_target(app_client), strip_faces=strip)
    if changes.get("description") or changes == EXACT:  # the sidecar has the right one
        assert export(app_client).error is None and len(sent(root)) == 2
        return
    assert (export(app_client).error, sent(root)) == ("video_keeps_data", {})
    assert status(app_client, pid) == "ready" and nothing_left(data_dir)
    again(app_client, job)  # of the job, not of this one
    assert export(app_client).error == "video_keeps_data"
    agree(app_client, job)
    assert export(app_client).error is None and len(sent(root)) == 2
    assert status(app_client, pid) == "exported"


def test_a_name_in_a_title(app_client: TestClient, data_dir: Path, root: Path, clip: Clip) -> None:
    """Of a person the user named; the file has no tag for people."""
    src = clip("camera.wmv")
    src.write_bytes(src.read_bytes().replace("Fatma Kaya".encode("utf-16-le"), bytes(20)))
    pid, other = (ready(app_client, data_dir, src, OLD, **KEEP) for _ in range(2))
    add_name(app_client, pid, "Yaz")
    add_name(app_client, other, "Kış")
    run(app_client, data_dir, [pid, other], folder_target(app_client), strip_faces=True)
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        errors = {e.photo_id: e.error for e in s.query(Export)}
    assert errors == {pid: "video_keeps_data", other: None}


def test_make_and_model_are_no_place_for_names() -> None:
    own = {f"IFD0:{k}": metadata.Tag("EXIF", "Camera", ["Canon"]) for k in ("Make", "Model")}
    assert not metadata.holds_back(Photo(date_kind="none"), own, ["Can"], strip=True)
    own["RIFF:Title"] = metadata.Tag("RIFF", "Audio", ["Canon"])  # a word that starts so
    assert metadata.holds_back(Photo(date_kind="none"), own, ["Can"], strip=True)


@pytest.mark.parametrize(
    ("name", "text"),
    [("é" * 200 + "x", "é" * 400), ("Παπαδημητρίου Αλέξανδρος", "é" * 20_000)],
    ids=["hostile", "long"],
)
def test_the_search_for_a_name_ends(name: str, text: str) -> None:
    own = {"RIFF:Title": metadata.Tag("RIFF", "Audio", [text])}
    start = time.process_time()
    assert not metadata.holds_back(Photo(date_kind="none"), own, [name], strip=True)
    assert time.process_time() - start < 5


def test_a_file_full_of_names_or_text_waits_without_a_search() -> None:
    names = metadata.Tag("XMP", "Image", [f"Person {i} Name" for i in range(1000)])
    title = metadata.Tag("RIFF", "Audio", ["word " * 4000])
    long = metadata.Tag("RIFF", "Audio", ["word " * 200_000])
    photo, start = Photo(date_kind="none"), time.process_time()
    own = {"RIFF:Title": title, "XMP-iptcExt:PersonInImage": names}
    assert metadata.holds_back(photo, own, [], strip=True)
    assert metadata.holds_back(photo, {"RIFF:Title": long}, ["Ayşe"], strip=True)
    many = {f"RIFF:T{i}": title for i in range(6)}  # each below the limit
    assert metadata.holds_back(photo, many, ["Ayşe"], strip=True)
    assert not metadata.holds_back(photo, {"RIFF:Title": long}, ["Ayşe"], strip=False)
    assert time.process_time() - start < 1


def ebml(ident: str, content: bytes) -> bytes:
    return bytes.fromhex(ident) + (len(content) | 1 << 56).to_bytes(8) + content


def test_the_tags_at_the_end_of_an_mkv(tmp_path: Path) -> None:
    head = ebml("1a45dfa3", ebml("4282", b"matroska"))
    tag = ebml("67c8", ebml("45a3", b"TITLE") + ebml("4487", "Ayşe dans".encode()))
    films = ebml("1f43b675", ebml("e7", b"\0") + ebml("a3", b"\x81\0\0\x80" + b"\x55" * 5000)) * 3
    info = ebml("1549a966", ebml("2ad7b1", (1_000_000).to_bytes(3)))
    src = tmp_path / "film.mkv"
    src.write_bytes(head + ebml("18538067", info + films + ebml("1254c367", ebml("7373", tag))))
    own = video_export._read(src)
    assert own and metadata.holds_back(Photo(date_kind="none"), own, ["Ayşe"], strip=True)


def test_a_lost_first_sector_is_unreadable(clip: Clip) -> None:
    src = clip("camera.wmv")
    src.write_bytes(bytes(2048) + src.read_bytes()[2048:])
    assert video_export._read(src) is None


PAGES = [
    ("Ольга", "utf-8"), ("Ольга", "cp1251"), ("Ελένη", "cp1253"), ("שרה", "cp1255"),
    ("فاطمة", "cp1256"), ("Şıi", "cp1254"), ("Zoë", "cp1252"),
]  # fmt: skip


@pytest.mark.parametrize(
    ("name", "text", "there"),
    [
        ("Işıl", "IŞIL SAHNEDE", True),
        ("Işıl", "IŞIL 1998", True),
        ("Işıl", "ISIL 1998", True),
        ("Işıl", "Isil 1998", True),
        ("IŞIL", "ışıl sahnede", True),
        ("İbrahim", "Ibrahim", True),
        ("İbrahim", "İBRAHİM", True),
        ("Ayşe", "Ayse", True),
        ("Ayşe", "Ays\u0327e", True),
        ("Ayşe", "AYŞE", True),
        ("Gülşah", "G?l?ah", True),
        ("İbrahim", "ibrahim", True),
        ("Ilgın", "ILGIN 2004", True),
        ("Ayşe", "Ayse 2004", True),
        ("İbrahim", "Ýbrahim'in d\xfcð\xfcn\xfc", True),  # Windows-1254 read as Latin
        ("Ayşe Işık", "Ay?e I??k", True),
        ("Ayşe", "AyÅ\x9fe", True),  # UTF-8 read as Latin
        *((n, n.encode(page).decode("latin-1"), True) for n, page in PAGES),
        ("Ольга", "Анна".encode("cp1251").decode("latin-1"), False),
        ("Ольга", "Îëüã\x81", False),
        ("Kış", "57 kbps", False),
        ("Şıi", "????? ???", False),  # nothing readable in it: no name for sure
        ("Ayşe", "Ayla", False),
        ("Ayşe Yılmaz", "Ayşe dans ediyor", True),
        ("Ayşe Yılmaz", "Yılmaz, Ayşe", True),
        ("Ayşe Yılmaz", "dugun_2004_ayse'nin", True),
        ("Ayşe Su", "su gibi", False),  # a word of two letters alone
        ("Su", "Su, 2004", True),
        *((n, "quality data, Samsung", False) for n in ("Ali", "Su", "Ata")),
        ("Søren", "Soren", True),
        ("Łukasz", "Lukasz", True),
        ("Đorđe", "Dorde", True),
        ("Jürgen Strauß", "STRAUSS 1999", True),
        ("Strauß", "Strau? 1999", True),
        ("Kære", "Kaere", True),
    ],
)
def test_a_name_in_turkish_letters(name: str, text: str, there: bool) -> None:
    own = {"RIFF:Title": metadata.Tag("RIFF", "Audio", [text])}
    photo = Photo(date_kind="none")
    assert metadata.holds_back(photo, own, [name], strip=True) is there
    assert metadata.holds_back(photo, own, [name], strip=False) is False


@pytest.mark.parametrize(("name", "page"), PAGES[1:])
def test_a_name_in_an_old_mp4(name: str, page: str, clip: Clip, tmp_path: Path) -> None:
    """exiftool takes the text of an MP4 for UTF-8 and has "?" for what is not."""
    raw = name.encode(page)
    src = tmp_path / "film.mp4"
    title = f"-ItemList:Title={'Q' * len(raw)}"
    subprocess.run(["exiftool", title, "-o", str(src), str(clip("h264_aac.mp4"))], check=True)
    old = src.read_bytes()
    assert old.count(b"Q" * len(raw)) == 1
    src.write_bytes(old.replace(b"Q" * len(raw), raw))
    own = metadata.read_video(src)
    assert metadata.holds_back(Photo(date_kind="none"), own, [name], strip=True)


def test_a_name_in_an_old_avi(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    src = clip("xvid_packed.avi")
    title = "İbrahim'in düğünü".encode("cp1254") + b"\0"
    info = b"INFOINAM" + len(title).to_bytes(4, "little") + title
    raw = src.read_bytes() + b"LIST" + len(info).to_bytes(4, "little") + info
    src.write_bytes(raw[:4] + (len(raw) - 8).to_bytes(4, "little") + raw[8:])
    pid = ready(app_client, data_dir, src, OLD, **KEEP)
    add_name(app_client, pid, "İbrahim")
    as_original(app_client, pid)
    run(app_client, data_dir, [pid], folder_target(app_client), strip_faces=True)
    assert (export(app_client).error, sent(root)) == ("video_keeps_data", {})


@pytest.mark.parametrize("name", ["camera.mts", "camera_dv.avi"])
@pytest.mark.parametrize("changes", [GONE, KEEP], ids=["gone", "kept"])
def test_a_date_inside_the_picture_stream(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip,
    name: str, changes: dict[str, Any],
) -> None:  # fmt: skip
    """No remux loses it: its packets are those of the source."""
    pid = ready(app_client, data_dir, clip(name), OLD, **changes)
    job = run(app_client, data_dir, [pid], folder_target(app_client))
    if changes == GONE:
        assert (export(app_client).error, sent(root)) == ("video_keeps_data", {})
        assert nothing_left(data_dir)
        agree(app_client, job)
    assert export(app_client).error is None
    [out] = sent(root).values()  # still the tagged one, which lost what it can
    assert out.suffix == (".mp4" if name == "camera.mts" else ".mov")


def test_only_that_answer_is_a_yes(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retry after any other error, or a second start of a worker, has asked nobody."""
    pid = ready(app_client, data_dir, clip("camera.wmv"), OLD, **GONE)
    connect = exports.open_transport
    down = [True]

    def nas(*a: Any) -> Any:
        if down[0]:
            raise TransportError("connect_failed")
        return connect(*a)

    monkeypatch.setattr(exports, "open_transport", nas)
    job = run(app_client, data_dir, [pid], folder_target(app_client))
    assert not sent(root)
    down[0] = False
    again(app_client, job)
    assert (export(app_client).error, sent(root)) == ("video_keeps_data", {})


@pytest.mark.parametrize("code", ["changed", "timeout", "no_memory"])
def test_a_passing_fault_gives_up_no_names(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip,
    monkeypatch: pytest.MonkeyPatch, code: str,
) -> None:  # fmt: skip
    pid = ready(app_client, data_dir, camera_file(clip), CAMERA, **KEEP)
    remux = video_tools.remux

    def fails(*_: Any, **__: Any) -> bool:
        raise video_tools.VideoError(code)

    monkeypatch.setattr(video_tools, "remux", fails)
    job = run(app_client, data_dir, [pid], folder_target(app_client), strip_faces=True)
    assert export(app_client).error == "video_failed"
    again(app_client, job)
    assert (export(app_client).error, sent(root)) == ("video_keeps_data", {})
    monkeypatch.setattr(video_tools, "remux", remux)  # it works again: no need for the original
    agree(app_client, job)
    [out] = sent(root).values()
    assert b"Fatma" not in out.read_bytes()


def test_a_new_container_that_takes_no_tags(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It goes with a sidecar: better than the original, which has the names."""
    src = camera_file(clip)
    pid = ready(app_client, data_dir, src, CAMERA, **KEEP)
    monkeypatch.setattr(metadata, "write_video", lambda *a, **kw: False)
    run(app_client, data_dir, [pid], folder_target(app_client), strip_faces=True)
    assert export(app_client).error is None
    files = {p.suffix: p for p in sent(root).values()}
    assert files.keys() == {".mp4", ".xmp"} and packets(files[".mp4"], "mov") == packets(src, "mov")
    assert all(b"Fatma" not in p.read_bytes() for p in files.values())


def test_a_phone_video_loses_its_date(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    """3GP with AMR sound: into a MOV."""
    src = clip("phone.3gp")
    pid = ready(app_client, data_dir, src, OLD, **GONE)
    run(app_client, data_dir, [pid], folder_target(app_client))
    assert export(app_client).error is None
    [out] = sent(root).values()
    assert out.suffix == ".mov" and packets(out, "mov") == packets(src, "mov")
    assert tags(out)["QuickTime:CreateDate"] == "0000:00:00 00:00:00"


# --- when in doubt ---


def test_a_rest_nobody_can_explain_sends_the_original(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    """Also when nobody has looked through the video yet."""
    vob = clip("dvd_ac3.vob")
    with vob.open("ab") as f:
        f.write(b"\xff" * (2 << 20))
    pid = ready(app_client, data_dir, vob)
    add_name(app_client, pid, PERSON)
    assert video(app_client, pid).export_as == "mp4"
    run(app_client, data_dir, [pid], folder_target(app_client))
    assert export(app_client).error is None
    files = sent(root)
    assert files.keys() == {f"{NAME}.vob", f"{NAME}.vob.xmp"}
    assert files[f"{NAME}.vob"].read_bytes() == vob.read_bytes()
    assert tags(files[f"{NAME}.vob.xmp"])["XMP-iptcExt:PersonInImage"] == PERSON
    assert video(app_client, pid).export_as == "original"
    assert source(app_client, data_dir, pid).exists()


def test_a_tag_that_is_not_there_after_writing(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = ready(app_client, data_dir, clip("divx3.avi"))
    put = metadata._put

    def forgets(src: Path | None, dst: Path, tags: dict[str, Any], *a: str, **kw: Any) -> None:
        put(src, dst, {k: v for k, v in tags.items() if k != "Keys:GPSCoordinates"}, *a, **kw)

    monkeypatch.setattr(metadata, "_put", forgets)
    job = run(app_client, data_dir, [pid], folder_target(app_client))
    assert (export(app_client).status, export(app_client).error) == ("failed", "metadata_failed")
    assert status(app_client, pid) == "ready" and not sent(root) and nothing_left(data_dir)
    assert source(app_client, data_dir, pid).exists()
    again(app_client, job)  # it would fail for ever: the original is always possible
    assert sent(root).keys() == {f"{NAME}.avi", f"{NAME}.avi.xmp"}
    assert video(app_client, pid).export_as == "mov"  # nothing was wrong with the video


@pytest.mark.parametrize("seed", [20, 4, 526])
def test_a_film_with_wrong_bytes_goes_out_as_it_is(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, seed: int
) -> None:
    pid = ready(app_client, data_dir, wrong_bytes(clip("vcd.mpg"), seed))
    run(app_client, data_dir, [pid], folder_target(app_client))
    assert export(app_client).error is None
    files = sent(root)
    assert files.keys() == {f"{NAME}.mpg", f"{NAME}.mpg.xmp"}
    assert files[f"{NAME}.mpg"].read_bytes() == source(app_client, data_dir, pid).read_bytes()


def test_changed_packets_never_leave(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = ready(app_client, data_dir, clip("divx3.avi"))
    real = metadata.write_video

    def breaks(src: Path, dst: Path, *args: Any, **kw: Any) -> bool:
        done = real(src, dst, *args, **kw)
        with dst.open("r+b") as f:
            f.seek(dst.stat().st_size // 2)
            f.write(b"broken")
        return done

    monkeypatch.setattr(metadata, "write_video", breaks)
    job = run(app_client, data_dir, [pid], folder_target(app_client))
    assert (export(app_client).status, export(app_client).error) == ("failed", "video_failed")
    assert status(app_client, pid) == "ready" and not sent(root) and nothing_left(data_dir)
    assert source(app_client, data_dir, pid).exists()
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert s.query(KnownFile).count() == 0
    monkeypatch.setattr(metadata, "write_video", real)
    again(app_client, job)
    assert sent(root).keys() == {f"{NAME}.mov"}
    assert status(app_client, pid) == "exported"


@pytest.mark.parametrize("code", ["changed", "timeout", "no_memory"])
def test_what_fails_twice_goes_out_as_it_is(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, code: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    def fails(*_: Any, **__: Any) -> bool:
        raise video_tools.VideoError(code)

    monkeypatch.setattr(video_tools, "remux", fails)
    pid = ready(app_client, data_dir, clip("divx3.avi"))
    job = run(app_client, data_dir, [pid], folder_target(app_client))
    assert export(app_client).error == "video_failed" and not sent(root)
    again(app_client, job)
    assert sent(root).keys() == {f"{NAME}.avi", f"{NAME}.avi.xmp"}
    assert video(app_client, pid).export_as == "mov"


def test_a_file_exiftool_refuses_goes_out_as_it_is(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    """The end of an MP4 that a disc did not give."""
    src = camera_file(clip)
    pid = ready(app_client, data_dir, src, CAMERA, **KEEP)
    path = source(app_client, data_dir, pid)
    path.write_bytes(path.read_bytes()[:-3000])
    run(app_client, data_dir, [pid], folder_target(app_client))
    assert export(app_client).error is None
    assert {p.rpartition("_001")[2] for p in sent(root)} == {".mp4", ".mp4.xmp"}


def test_a_full_disk_is_the_problem_of_this_video_only(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    movie, wmv = (ready(app_client, data_dir, clip(n)) for n in ("divx3.avi", "wmv2.wmv"))
    photo = add_photo(app_client, data_dir)
    size = source(app_client, data_dir, movie).stat().st_size
    room = 2 * size + video_export.CHUNK_FREE  # less than a remux and its tagged copy
    monkeypatch.setattr(video_export.disc_store, "free", lambda _: room)
    run(app_client, data_dir, [movie, wmv, photo], folder_target(app_client))
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        errors = {e.photo_id: e.error for e in s.query(Export)}
    assert errors == {movie: "disk_full", wmv: None, photo: None}
    assert source(app_client, data_dir, movie).exists()


def test_the_room_for_unpacked_sound(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADPCM grows to four times its size, and there are two copies for a while."""
    pid = ready(app_client, data_dir, clip("mjpeg_adpcm.avi"))
    size = source(app_client, data_dir, pid).stat().st_size
    room = int(2.2 * size) + video_export.CHUNK_FREE  # enough if the sound stayed as it is
    monkeypatch.setattr(video_export.disc_store, "free", lambda _: room)
    run(app_client, data_dir, [pid], folder_target(app_client))
    assert export(app_client).error == "disk_full"


# --- names ---


def test_two_videos_of_one_name(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    a, b = (ready(app_client, data_dir, clip(n)) for n in ("wmv2.wmv", "wmv2.wmv"))
    run(app_client, data_dir, [a, b], folder_target(app_client))
    stems = (NAME, f"{NAME}-{b[-6:]}")
    assert sent(root).keys() == {f"{s}{x}" for s in stems for x in (".wmv", ".wmv.xmp")}


def test_the_sidecar_of_someone_else_stays(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    pid, target = ready(app_client, data_dir, clip("wmv2.wmv")), folder_target(app_client)
    (root / "inbox").mkdir()
    (root / "inbox" / f"{NAME}.wmv.xmp").write_text("theirs")
    for _ in range(2):  # the second time it takes its own name again
        run(app_client, data_dir, [pid], target)
        mine = f"{NAME}-{pid[-6:]}.wmv"
        assert sent(root).keys() == {f"{NAME}.wmv.xmp", mine, f"{mine}.xmp"}
    assert sent(root)[f"{NAME}.wmv.xmp"].read_text() == "theirs"


def test_a_retry_leaves_no_sidecar_behind(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a death between the sidecar and the video, and after one behind both of them; also
    when the name is another one by then."""
    pid = ready(app_client, data_dir, clip("wmv2.wmv"))
    real = FolderTransport._put

    def refuses(self: FolderTransport, src: Path, name: str) -> str:
        if name.endswith(".wmv"):
            raise TransportError("upload_failed")
        return real(self, src, name)

    monkeypatch.setattr(FolderTransport, "_put", refuses)
    job = run(app_client, data_dir, [pid], folder_target(app_client))
    assert sent(root).keys() == {f"{NAME}.wmv.xmp"} and status(app_client, pid) == "ready"
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.get_one(Photo, pid).place_name = "Kars"
    again(app_client, job)
    assert sent(root).keys() == {"1999-07-04_Kars_001.wmv.xmp"}
    monkeypatch.setattr(FolderTransport, "_put", real)
    again(app_client, job)
    assert sent(root).keys() == {"1999-07-04_Kars_001.wmv", "1999-07-04_Kars_001.wmv.xmp"}
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.query(Export).one().status = "running"  # it died before it noted the end
        s.get_one(Photo, pid).place_name = "Bursa"
    again(app_client, job)
    assert sent(root).keys() == {"1999-07-04_Bursa_001.wmv", "1999-07-04_Bursa_001.wmv.xmp"}


def named(client: TestClient, pid: str, **kw: Any) -> None:
    with Session(client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        for name, value in kw.items():
            setattr(s.get_one(Photo, pid), name, value)


def as_original(client: TestClient, pid: str, as_: str = "original") -> None:
    with Session(client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.get_one(Video, pid).export_as = as_


@pytest.mark.parametrize("name", ["divx3.avi", "h264_aac.mp4"])
def test_an_old_sidecar_goes_when_the_video_needs_none(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip,
    monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:  # fmt: skip
    """It may hold a name that the user took back since."""
    pid = ready(app_client, data_dir, clip(name))
    add_name(app_client, pid, PERSON)
    as_original(app_client, pid)
    real = FolderTransport._put

    def refuses(self: FolderTransport, src: Path, name: str) -> str:
        if not name.endswith(".xmp"):
            raise TransportError("upload_failed")
        return real(self, src, name)

    monkeypatch.setattr(FolderTransport, "_put", refuses)
    job = run(app_client, data_dir, [pid], folder_target(app_client), strip_faces=False)
    assert [p.suffix for p in sent(root).values()] == [".xmp"]
    monkeypatch.setattr(FolderTransport, "_put", real)
    as_original(app_client, pid, "mp4")
    again(app_client, job)
    assert export(app_client).error is None
    assert [p.suffix for p in sent(root).values()] == [".mov" if name == "divx3.avi" else ".mp4"]


@pytest.mark.parametrize("edited", [False, True])
def test_the_sidecar_of_an_earlier_export_goes_too(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, edited: bool
) -> None:
    pid, target = ready(app_client, data_dir, clip("h264_aac.mp4")), folder_target(app_client)
    add_name(app_client, pid, PERSON)
    (root / "inbox").mkdir()
    (root / "inbox" / f"{NAME}.mp4").write_text("another's")
    as_original(app_client, pid)
    run(app_client, data_dir, [pid], target)
    mine = f"{NAME}-{pid[-6:]}.mp4"
    assert sent(root).keys() == {f"{NAME}.mp4", mine, f"{mine}.xmp"}
    if edited:  # by a photo program: no longer what we sent
        sent(root)[f"{mine}.xmp"].write_text("theirs")
    as_original(app_client, pid, "mp4")
    run(app_client, data_dir, [pid], target, strip_faces=True)
    if edited:
        assert export(app_client).error == "old_file_left"
        assert sent(root)[f"{mine}.xmp"].read_text() == "theirs"
    else:
        assert export(app_client).error is None
        assert sent(root).keys() == {f"{NAME}.mp4", mine}


@pytest.mark.parametrize("name", ["wmv2.wmv", "h264_aac.mp4"])
def test_a_sidecar_somebody_wrote_beside_ours(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, name: str
) -> None:
    """digiKam puts its own under the very same name."""
    pid, target = ready(app_client, data_dir, clip(name)), folder_target(app_client)
    (root / "inbox").mkdir()
    end = name[-4:]
    (root / "inbox" / f"{NAME}{end}").write_text("another's")
    run(app_client, data_dir, [pid], target)
    theirs = root / "inbox" / f"{NAME}-{pid[-6:]}{end}.xmp"
    theirs.write_text("theirs")
    run(app_client, data_dir, [pid], target)
    assert export(app_client).error is None
    assert theirs.read_text() == "theirs" and f"{NAME}-{pid}{end}" in sent(root)


def test_characters_no_xml_can_hold(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    texts = {"place_name": "Ka\x0bdıköy\x01", "description": "Düğ\ufffeün\uffff\x00 ok"}
    ids = [ready(app_client, data_dir, clip(n), **texts) for n in ("wmv2.wmv", "divx3.avi")]
    add_name(app_client, ids[0], "Ay\x02şe")
    ids.append(add_photo(app_client, data_dir))
    named(app_client, ids[-1], **texts)
    run(app_client, data_dir, ids, folder_target(app_client))
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert [e.error for e in s.query(Export)] == [None] * 3
    [sidecar] = [p for p in sent(root).values() if p.suffix == ".xmp"]
    [mov] = [p for p in sent(root).values() if p.suffix == ".mov"]
    [jpg] = [p for p in sent(root).values() if p.suffix == ".jpg"]
    for found in (tags(sidecar), tags(mov), tags(jpg)):
        assert found["XMP-iptcCore:Location"] == "Kadıköy"
        assert found["XMP-dc:Description"] == "Düğün ok"
    assert tags(sidecar)["XMP-iptcExt:PersonInImage"] == "Ayşe"


# --- while it is sent ---


def edits(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, pid: str, during: str, change: Any
) -> list[int]:
    """`change` happens once, while the video is prepared or uploaded."""
    owners = {"prepare": video_export, "export_file": exports, "put": FolderTransport}
    owner, name = owners[during], during
    real, calls = getattr(owner, name), [0]

    def slow(*a: Any, **kw: Any) -> Any:
        out = real(*a, **kw)
        calls[0] += 1
        if calls[0] == 1:
            change()
        return out

    monkeypatch.setattr(owner, name, slow)
    return calls


@pytest.mark.parametrize("during", ["prepare", "put"])
@pytest.mark.parametrize("what", ["text", "name"])
def test_an_edit_during_a_send_is_sent_too(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip,
    monkeypatch: pytest.MonkeyPatch, during: str, what: str,
) -> None:  # fmt: skip
    assert app_client.patch("/api/cleanup", json={"policy": "auto"}).is_success
    pid = ready(app_client, data_dir, clip("h264_aac.mp4"))

    def change() -> None:
        if what == "name":
            add_name(app_client, pid, PERSON)
        else:
            named(app_client, pid, description="Yeni yazı")

    calls = edits(monkeypatch, app_client, pid, during, change)
    r = app_client.post(
        "/api/exports", json={"photo_ids": [pid], "target_id": folder_target(app_client)}
    )
    job = r.json()["job_id"]
    with pytest.raises(jobs.Again):
        run_export(payload(app_client, job))
    assert status(app_client, pid) == "ready" and export(app_client).status == "queued"
    assert source(app_client, data_dir, pid).exists()
    assert len(sent(root)) == (during == "put")  # what is old before the upload stays here
    run_export(payload(app_client, job))
    assert calls == [2]
    [out] = sent(root).values()
    found = tags(out)
    if what == "name":
        assert found["XMP-iptcExt:PersonInImage"] == PERSON
    else:
        assert found["XMP-dc:Description"] == "Yeni yazı"


@pytest.mark.parametrize("during", ["export_file", "put"])
def test_a_photo_edited_during_its_send_goes_again(
    app_client: TestClient, data_dir: Path, root: Path, monkeypatch: pytest.MonkeyPatch, during: str
) -> None:
    pid = add_photo(app_client, data_dir)
    calls = edits(
        monkeypatch, app_client, pid, during, lambda: named(app_client, pid, description="Yeni")
    )
    with pytest.raises(jobs.Again):
        run(app_client, data_dir, [pid], folder_target(app_client))
    assert status(app_client, pid) == "ready" and len(sent(root)) == (during == "put")
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        job = s.query(Job).filter_by(kind="export").one().id
    run_export(payload(app_client, job))
    assert calls == [2] and status(app_client, pid) == "exported"
    [out] = sent(root).values()
    assert tags(out)["XMP-dc:Description"] == "Yeni"


def test_a_connection_does_not_wait_for_the_next_video(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server hangs up on one that says nothing for minutes."""
    monkeypatch.setattr(exports, "IDLE_SECONDS", 0.0)
    open_: list[Any] = []

    class Strict(FolderTransport):
        silent = False

        def __init__(self, *a: Any) -> None:
            super().__init__(*a)
            open_.append(self)

        def exists(self, name: str) -> bool:
            if self.silent:
                raise TransportError("upload_failed")
            return super().exists(name)

    monkeypatch.setattr(exports, "FolderTransport", Strict)
    prepare = video_export.prepare

    def slow(*a: Any, **kw: Any) -> Any:
        for t in open_:
            t.silent = True
        return prepare(*a, **kw)

    monkeypatch.setattr(video_export, "prepare", slow)
    ids = [ready(app_client, data_dir, clip(n)) for n in ("wmv2.wmv", "camera.wmv")]
    ids.append(add_photo(app_client, data_dir))
    run(app_client, data_dir, ids, folder_target(app_client))
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert [e.error for e in s.query(Export)] == [None] * 3


def test_one_new_connection_after_a_long_preparation() -> None:
    opened: list[Any] = []

    def connect() -> Any:
        opened.append(FakeLine())
        return opened[-1]

    line = exports.Line(connect)
    line.used -= 10 * exports.IDLE_SECONDS
    line.get()  # to look at the names there
    line.put()
    assert [t.closed for t in opened] == [True, False]


class FakeLine:
    closed = False

    def put(self) -> str:
        return "ref"

    def close(self) -> None:
        self.closed = True


def test_a_target_that_went_away_stops_the_work_for_it(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not one long preparation after the other for nothing."""
    monkeypatch.setattr(exports, "IDLE_SECONDS", -1.0)
    connect, prepare, seen = exports.open_transport, video_export.prepare, list[str]()

    def once(*a: Any) -> Any:
        if seen:
            raise TransportError("connect_failed")
        return connect(*a)

    def noted(*a: Any, **kw: Any) -> Any:
        seen.append("prepared")
        return prepare(*a, **kw)

    monkeypatch.setattr(exports, "open_transport", once)
    monkeypatch.setattr(video_export, "prepare", noted)
    ids = [ready(app_client, data_dir, clip(n)) for n in ("wmv2.wmv", "camera.wmv")]
    run(app_client, data_dir, ids, folder_target(app_client))
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        rows = [(e.status, e.error, e.attempts) for e in s.query(Export)]
    assert rows == [("failed", "connect_failed", 1)] * 2 and seen == ["prepared"]


def test_the_work_of_a_killed_worker_goes_with_the_next_send(
    app_client: TestClient, data_dir: Path, root: Path
) -> None:
    pid, target = add_photo(app_client, data_dir), folder_target(app_client)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        rows = [Export(photo_id=pid, target_id=target, status=x) for x in ("running", "failed")]
        s.add_all(rows)
        s.flush()
        begun, dead = (f"export-{e.id}" for e in rows)
        s.add(Job(kind="export", status="running", payload={"export_ids": [rows[0].id]}))
    for name in (begun, dead, "export-gone", pid):
        (data_dir / "work" / name).mkdir(parents=True)
    run(app_client, data_dir, [pid], target)
    assert {p.name for p in (data_dir / "work").iterdir()} == {begun, pid}


def test_a_name_without_a_program_for_it(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    """Immich takes no .asf and no .dat; the same bytes have a name it takes."""
    src = clip("wmv2.wmv")
    pid = ready(app_client, data_dir, src.rename(src.with_name("a.asf")))
    run(app_client, data_dir, [pid], folder_target(app_client))
    assert sent(root).keys() == {f"{NAME}.wmv", f"{NAME}.wmv.xmp"}


# --- targets ---


def test_sftp_gets_the_sidecar_first(
    app_client: TestClient, data_dir: Path, sftp: tuple[SftpServer, Path], clip: Clip,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    srv, there = sftp
    order: list[str] = []
    real = SftpTransport._put
    monkeypatch.setattr(
        SftpTransport, "_put", lambda t, src, name: order.append(name) or real(t, src, name)
    )
    pid = ready(app_client, data_dir, clip("wmv2.wmv"))
    body = {"kind": "sftp", "name": "s", "config": sftp_cfg(srv), "secret": PASSWORD}
    target = app_client.post("/api/targets", json=body)
    assert target.status_code == 201, target.text
    run(app_client, data_dir, [pid], target.json()["id"])
    assert export(app_client).error is None
    assert order == [f"{NAME}.wmv.xmp", f"{NAME}.wmv"]
    assert {p.name for p in there.rglob("*.*")} >= set(order)


@pytest.mark.parametrize(
    ("name", "ext", "mime"),
    [("wmv2.wmv", ".wmv", "video/x-ms-wmv"), ("divx3.avi", ".mov", "video/quicktime")],
)
def test_immich_gets_a_video_and_its_sidecar(
    app_client: TestClient, data_dir: Path, clip: Clip, monkeypatch: pytest.MonkeyPatch,
    name: str, ext: str, mime: str,
) -> None:  # fmt: skip
    fake, real = FakeImmich(), httpx.Client
    monkeypatch.setattr(
        transports.httpx, "Client", lambda **_: real(transport=httpx.MockTransport(fake.handler))
    )
    pid = ready(app_client, data_dir, clip(name))
    body = {"kind": "immich", "name": "i", "config": {"url": "http://immich.test"}}
    target = app_client.post("/api/targets", json=body | {"secret": "key-1"}).json()["id"]
    run(app_client, data_dir, [pid], target)
    assert export(app_client).status == "done"
    [upload] = fake.uploads
    head = f'name="assetData"; filename="{NAME}{ext}"\r\nContent-Type: {mime}\r\n'.encode()
    assert head in upload.content
    assert b"1999-07-04T00:00:00+00:00" in upload.content
    side = f'name="sidecarData"; filename="{NAME}{ext}.xmp"'.encode()
    assert (side in upload.content) == (ext == ".wmv")
    assert upload.extensions["timeout"]["read"] == 600


@pytest.fixture
def sink() -> Iterator[tuple[str, list[int]]]:
    """An Immich that only counts the bytes it gets."""
    got: list[int] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def _answer(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "12")
            self.end_headers()
            self.wfile.write(b'{"id": "a1"}')

        do_GET = _answer

        def do_POST(self) -> None:
            left = size = int(self.headers["Content-Length"])
            buffer = memoryview(bytearray(1 << 16))
            while left:
                left -= self.rfile.readinto(buffer[: min(left, 1 << 16)])  # type: ignore[attr-defined]
            got.append(size)
            self._answer()

        def log_message(self, *_: Any) -> None:
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}", got
        server.shutdown()


@pytest.mark.parametrize("kind", ["immich", "sftp"])
def test_no_whole_video_in_memory(
    tmp_path: Path,
    kind: str,
    sink: tuple[str, list[int]],
    sftp: tuple[SftpServer, Path],
) -> None:
    size = 200 << 20
    src = tmp_path / "long.mp4"
    with src.open("wb") as f:
        f.truncate(size)
    url, got = sink
    t: transports.Transport
    if kind == "immich":
        t = ImmichTransport(IMMICH | {"url": url}, "key")
    else:
        t = SftpTransport(sftp_cfg(sftp[0]), PASSWORD, lambda _: None)
    with t:
        tracemalloc.start()
        try:
            t.put(src, "long.mp4")
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    assert peak < 24 << 20
    assert kind == "sftp" or got[0] > size


# --- meanwhile ---


@pytest.mark.parametrize("fails", [False, True])
def test_videos_deleted_while_one_is_sent(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip, fails: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The rest of the job goes on."""
    gone = [ready(app_client, data_dir, clip("wmv2.wmv")) for _ in range(2)]
    photo = add_photo(app_client, data_dir)
    real = FolderTransport._put

    def put(self: FolderTransport, src: Path, name: str) -> str:
        if name.endswith(".wmv"):
            with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
                for pid in gone:
                    s.delete(s.get_one(Photo, pid))
            if fails:
                raise TransportError("upload_failed")
        return real(self, src, name)

    monkeypatch.setattr(FolderTransport, "_put", put)
    run(app_client, data_dir, [*gone, photo], folder_target(app_client))
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        assert [(e.photo_id, e.status) for e in s.query(Export)] == [(photo, "done")]
        assert s.query(Video).count() == 0


def test_a_missing_file_is_no_export(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    pid = ready(app_client, data_dir, clip("wmv2.wmv"))
    source(app_client, data_dir, pid).unlink()
    run(app_client, data_dir, [pid], folder_target(app_client))
    assert export(app_client).status == "failed" and status(app_client, pid) == "ready"
    assert nothing_left(data_dir)


# --- the user's yes to one item ---


def held(client: TestClient, data: Path, clip: Clip, *more: str) -> tuple[str, list[str]]:
    """A job with an original that waits for its yes, and the photos `more`."""
    ids = [ready(client, data, clip("camera.wmv"), OLD, **GONE), *more]
    return run(client, data, ids, folder_target(client)), ids


def row(client: TestClient, pid: str) -> str:
    with Session(client.app.state.engine) as s:  # type: ignore[attr-defined]
        return s.query(Export).filter_by(photo_id=pid).one().id


def test_only_its_own_retry_sends_a_held_original(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    photo = add_photo(app_client, data_dir)
    (data_dir / "r" / "p.jpg").rename(data_dir / "r" / "away")
    job, (pid, _) = held(app_client, data_dir, clip, photo)
    assert not sent(root)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.get_one(Job, job).status = JobStatus.FAILED
    got = app_client.get("/api/exports/summary", params={"job_id": job}).json()
    assert (got["failed"], got["held"]) == (2, 1)
    assert [e["photo_id"] for e in got["errors"]] == [pid, photo]

    (data_dir / "r" / "away").rename(data_dir / "r" / "p.jpg")
    assert app_client.post(f"/api/jobs/{job}/retry").status_code == 202
    slices(app_client, job)
    assert [p.suffix for p in sent(root).values()] == [".jpg"]
    r = app_client.post(f"/api/jobs/{job}/retry")  # nothing but the held one is left
    assert (r.status_code, r.json()["detail"]) == (409, "nothing_to_retry")
    assert app_client.get(f"/api/jobs/{job}").json()["status"] == "failed"

    r = app_client.post(f"/api/exports/{row(app_client, pid)}/retry")
    assert (r.status_code, r.json()["id"], r.json()["status"]) == (202, job, "queued")
    r = app_client.post(f"/api/exports/{row(app_client, pid)}/retry")
    assert (r.status_code, r.json()["detail"]) == (409, "job_not_failed")
    slices(app_client, job)
    assert len(sent(root)) == 3 and status(app_client, pid) == "exported"
    assert app_client.get(f"/api/jobs/{job}").json()["status"] == "done"


def test_a_retry_of_one_export(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    """Of one that failed for another reason too; the others stay as they are."""
    a, b = (add_photo(app_client, data_dir) for _ in range(2))
    (data_dir / "r" / "p.jpg").rename(data_dir / "r" / "away")
    job, (pid, *_) = held(app_client, data_dir, clip, a, b)
    (data_dir / "r" / "away").rename(data_dir / "r" / "p.jpg")
    url = f"/api/exports/{row(app_client, a)}/retry"
    assert app_client.post(url).json()["detail"] == "job_not_failed"
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        of_it = s.get_one(Job, job)
        of_it.status, of_it.payload = JobStatus.FAILED, {**of_it.payload, "sliced": True}
    assert app_client.post(url).status_code == 202
    slices(app_client, job)
    with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
        errors = {e.photo_id: e.error for e in s.query(Export)}
    assert errors == {pid: "video_keeps_data", a: None, b: "upload_failed"}
    r = app_client.post(url)
    assert (r.status_code, r.json()["detail"]) == (409, "export_not_failed")
    assert app_client.post("/api/exports/x/retry").status_code == 404


@pytest.mark.parametrize("way", ["death", "new send", "edit", "edit before", "away"])
def test_no_other_way_into_the_queue_is_a_yes(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip,
    monkeypatch: pytest.MonkeyPatch, way: str,
) -> None:  # fmt: skip
    job, [pid] = held(app_client, data_dir, clip)
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.get_one(Job, job).status = JobStatus.FAILED
    if way == "new send":
        with Session(app_client.app.state.engine) as s:  # type: ignore[attr-defined]
            target = s.query(Export).one().target_id
        run(app_client, data_dir, [pid], target)
        assert (export(app_client).error, sent(root)) == ("video_keeps_data", {})
        return
    assert app_client.post(f"/api/exports/{row(app_client, pid)}/retry").status_code == 202
    if way == "death":  # while it was sent, before the target had it

        def dies(*_: Any, **__: Any) -> str:
            raise KeyboardInterrupt

        with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
            m.setattr(FolderTransport, "put", dies)
            slices(app_client, job)
    elif way == "away":  # the yes was for that send; the job's retry is none

        def away(*_: Any) -> Any:
            raise TransportError("connect_failed")

        with monkeypatch.context() as m:
            m.setattr(exports, "open_transport", away)
            slices(app_client, job)
        assert export(app_client).error == "connect_failed"
        assert app_client.post(f"/api/jobs/{job}/retry").status_code == 202
    elif way == "edit before":  # the yes was for what was there then
        named(app_client, pid, description="Yeni")
    else:
        edits(monkeypatch, app_client, pid, "prepare",
              lambda: named(app_client, pid, description="Yeni"))  # fmt: skip
    slices(app_client, job)
    assert (export(app_client).error, sent(root)) == ("video_keeps_data", {})


def test_candidates_say_what_is_a_video_and_still_searched(
    app_client: TestClient, data_dir: Path, root: Path, clip: Clip
) -> None:
    photo = add_photo(app_client, data_dir)
    clips = {
        ready(app_client, data_dir, clip("wmv2.wmv")): scan
        for scan in (("waiting", True), ("running", True), ("waiting", False), ("done", True))
    }
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        for pid, (scan, wanted) in clips.items():
            v = s.get_one(Video, pid)
            v.scan, v.scan_faces = scan, wanted
    got = app_client.get("/api/exports/candidates").json()
    assert not any(c["looking"] for c in got)  # no job: nobody is looking
    with Session(app_client.app.state.engine) as s, s.begin():  # type: ignore[attr-defined]
        s.add(Job(kind="video_scan", status="queued", payload={}))
    got = app_client.get("/api/exports/candidates").json()
    assert {c["id"]: (c["media"], c["looking"]) for c in got} == {
        photo: ("photo", False),
        **{pid: ("video", v in (("waiting", True), ("running", True))) for pid, v in clips.items()},
    }
