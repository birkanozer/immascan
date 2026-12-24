"""ffmpeg on the clips of clips/SOURCES.md. The checks here run ffmpeg in their own way
(`frame_md5`), not through what `remux` compares."""

import contextlib
import hashlib
import http.server
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from immascan_api import video_tools
from immascan_api.video_tools import Audio, Plan, Probe, VideoError

type Clip = Callable[[str], Path]
DOCKERFILE = Path(__file__).parents[3] / "docker" / "Dockerfile"
EMPTY = hashlib.md5(b"").hexdigest()  # an AVI marks a repeated picture with an empty packet

# name: demuxer, picture, how it leaves, what happens to its sound
CLIPS: dict[str, tuple[str, str, Plan]] = {
    "dvd_ac3.vob": ("mpeg", "mpeg2video", Plan("mp4", ("copy",))),
    "dvd_lpcm16.vob": ("mpeg", "mpeg2video", Plan("mov", ("pcm_s16be",))),
    "dvd_lpcm24.vob": ("mpeg", "mpeg2video", Plan("mov", ("pcm_s24be",))),
    "dvd_damaged.vob": ("mpeg", "mpeg2video", Plan("mp4", ("copy",))),
    "title.vob": ("mpeg", "mpeg2video", Plan("mp4", ("copy",))),
    "xvid_packed.avi": ("avi", "mpeg4", Plan("mp4", ("copy",))),
    "divx3.avi": ("avi", "msmpeg4v3", Plan("mov", ("copy",))),
    "dv.dv": ("dv", "dvvideo", Plan("mov", ("copy",))),
    "mjpeg_adpcm.avi": ("avi", "mjpeg", Plan("mov", ("pcm_s16be",))),
    "avchd.mts": ("mpegts", "h264", Plan("mp4", ("copy",))),
    "h264_aac.mp4": ("mov", "h264", Plan("mp4", ("copy",))),
    "faces.mp4": ("mov", "h264", Plan("mp4")),
    "uhd.mp4": ("mov", "h264", Plan("mp4")),
    "wmv2.wmv": ("asf", "wmv2", Plan("original")),
    "vcd.mpg": ("mpeg", "mpeg1video", Plan("mp4", ("copy",))),
}
REMUXED = [n for n, (kind, _, p) in CLIPS.items() if kind != "mov" and p.export_as != "original"]


def ffmpeg(*args: str, tool: str = "ffmpeg") -> str:
    exe = Path(os.environ["IMMASCAN_FFMPEG_DIR"]) / tool
    return subprocess.run(
        [exe, "-v", "error", *args], capture_output=True, text=True, check=True
    ).stdout


def source(path: Path, kind: str) -> list[str]:
    long = ["-probesize", "50M", "-analyzeduration", "100M"] if kind in ("mpeg", "mpegts") else []
    return [*long, "-f", kind, "-i", str(path)]


def frame_md5(of: list[str], *how: str) -> list[tuple[int, float, str]]:
    """(stream, seconds, MD5) of every packet or frame that comes out."""
    out = ffmpeg(*of, *how, "-f", "framemd5", "-")
    base = {
        int(n): int(a) / int(b) for n, a, b in re.findall(r"^#tb (\d+): (\d+)/(\d+)", out, re.M)
    }
    rows = [line.split(",") for line in out.splitlines() if not line.startswith("#")]
    return [(int(r[0]), int(r[2]) * base[int(r[0])], r[5].strip()) for r in rows]


def wrong_bytes(film: Path, seed: int) -> Path:
    """1 byte in 1000, as a drive returns them from a disc whose sectors have no check sum."""
    rng, b = random.Random(seed), bytearray(film.read_bytes())
    for _ in range(len(b) // 1000):
        b[int(rng.random() * len(b))] = int(rng.random() * 256)
    film.write_bytes(b)
    return film


def slide_show(vob: Path, *, sound: float = 1) -> Path:
    """dvd_ac3.vob with 3 of its pictures, one every 2 s, each shown until the next one; music for
    this share of its 6 s."""
    raw, es = vob.read_bytes(), vob.with_name("slides.m2v")
    ffmpeg("-y", *source(vob, "mpeg"), "-map", "0:V:0", "-c", "copy", "-f", "rawvideo", str(es))
    whole, start = es.read_bytes(), bytes.fromhex("000001b3")
    groups = [start + g for g in whole.split(start)[1:]]
    slides = []
    for i in (0, 4, 8):  # the first picture of a group stands alone
        second = groups[i].index(bytes.fromhex("00000100"), groups[i].index(b"\0\0\1\0") + 4)
        dts = 45000 + i * 45000  # a group is half a second
        stamps = [
            bytes([mark | t >> 29 & 14, t >> 22 & 255, t >> 14 & 254 | 1, t >> 7 & 255])
            + bytes([t << 1 & 254 | 1])
            for mark, t in ((0x31, dts + 3600), (0x11, dts))
        ]
        content = b"\x80\xc0\x0a" + b"".join(stamps) + groups[i][:second]
        slides.append(b"\0\0\1\xe0" + len(content).to_bytes(2) + content)
    sectors = [raw[i : i + 2048] for i in range(0, len(raw), 2048)]
    music = [s for s in sectors if s[14:18] == b"\0\0\1\xbd"]
    third = len(music) // 3
    out = sectors[0]
    for i, slide in enumerate(slides):
        out += music[0][:14] + slide  # behind the clock of a pack
        out += b"".join(music[: round(len(music) * sound)][i * third : (i + 1) * third])
    path = vob.with_name("slides.vob")
    path.write_bytes(out)
    return path


def sound_after_picture(of: list[str]) -> float:
    show = ["-of", "default=nw=1:nk=1", "-show_entries", "stream=start_time", "-select_streams"]
    v, a = (float(ffmpeg(*of, *show, s, tool="ffprobe").split()[0]) for s in ("V:0", "a:0"))
    return a - v


def remuxed(path: Path) -> tuple[Path, Probe, Plan]:
    kind = video_tools.demuxer(path.read_bytes()[: video_tools.HEAD], path.suffix)
    assert kind
    p = video_tools.probe(path, kind)
    plan = video_tools.plan(p)
    out = path.with_name(f"work.{plan.export_as}")
    video_tools.remux(path, out, p, plan)
    return out, p, plan


def test_the_build_is_lgpl_and_reads_only_files(clip: Clip) -> None:
    assert "GNU Lesser General Public" in ffmpeg("-L")
    pinned = re.search(r"^ENV FFMPEG_URL=.*/ffmpeg-([\d.]+)\.tar", DOCKERFILE.read_text(), re.M)
    assert pinned and f"ffmpeg version {pinned[1]} " in ffmpeg("-version")
    assert not re.search(r"enable-(gpl|version3|nonfree)", ffmpeg("-buildconf"))
    assert set(re.findall(r"^  (\w+)$", ffmpeg("-protocols"), re.M)) == {"file", "pipe"}


@pytest.mark.parametrize("name", CLIPS)
def test_what_a_clip_is_and_how_it_leaves(clip: Clip, name: str) -> None:
    path = clip(name)
    kind, codec, plan = CLIPS[name]
    assert video_tools.demuxer(path.read_bytes()[: video_tools.HEAD], path.suffix) == kind
    p = video_tools.probe(path, kind)
    assert (p.codec, p.subtitles) == (codec, False)
    assert video_tools.plan(p) == plan
    assert p.interlaced == (name.endswith((".vob", ".mts")))
    if name.endswith(".vob"):
        assert (p.width, p.height, p.aspect) == (160, 120, 1.0)


def packs(film: Path, **renamed: int) -> None:
    """Give the first packs of a kind (sound or picture) another stream number, as a wrong byte
    does: `picture=2` is 0xE0 to 0xE2 in one pack, `sound=1` 0xC0 to 0xC1."""
    b = bytearray(film.read_bytes())
    for kind, n in renamed.items():
        start = b"\0\0\1" + (b"\xe0" if kind == "picture" else b"\xc0")
        at = next(i for i in range(0, len(b), 2324) if b[i + 12 : i + 16] == start)
        b[at + 15] += n
    film.write_bytes(b)


def test_streams_that_wrong_bytes_made_are_none(clip: Clip) -> None:
    film = wrong_bytes(clip("vcd.mpg"), 526)
    packs(film, picture=2)
    seen = ffmpeg("-show_entries", "stream=id", "-of", "csv=p=0", *source(film, "mpeg"),
                  tool="ffprobe").split()  # fmt: skip
    assert len(seen) == 4 and "0x1e0" not in seen[:1]
    p = video_tools.probe(film, "mpeg")
    assert (p.codec, p.width, p.height) == ("mpeg1video", 352, 288)
    assert (p.audio, p.picture) == ((Audio("mp2", 44100, 16),), "0x1e0")
    assert video_tools.plan(p) == Plan("original")
    (film.parent / "poster").mkdir()
    args = film, "mpeg", 0, 4, film.parent / "poster", p.codec
    assert len(video_tools.frames(*args, p.picture)) >= 2


def test_a_short_sound_is_never_dropped_silently(clip: Clip) -> None:
    """It may be a real one: not listed, but the film leaves as it is."""
    film = clip("vcd.mpg")
    film.write_bytes(film.read_bytes() * 2)  # one pack is less than 1 % then
    packs(film, sound=1)
    p = video_tools.probe(film, "mpeg")
    assert len(p.audio) == 1 and p.picture
    assert video_tools.plan(p) == Plan("original")
    out = film.with_name("work.mp4")
    assert video_tools.remux(film, out, p, Plan("mp4"), to_look=True) is False
    assert not video_tools.remux(film, out, p, Plan("mp4"), to_look=True, count=True)


def test_a_second_sound_of_a_film_stays(clip: Clip) -> None:
    film = clip("dvd_ac3.vob")
    two = film.with_name("two.vob")
    raw = film.read_bytes()
    # each sector with sound once more, as the second language
    sectors = [raw[i : i + 2048] for i in range(0, len(raw), 2048)]
    b = bytearray()
    for sector in sectors:
        b += sector
        at = sector.find(b"\0\0\1\xbd")
        if 0 <= at < 64:
            other = bytearray(sector)
            other[at + 9 + sector[at + 8]] += 1  # the substream: 0x80, 0x81
            b += other
    two.write_bytes(b)
    p = video_tools.probe(two, "mpeg")
    assert len(p.audio) == 2 and p.picture is None
    assert video_tools.plan(p) == Plan("mp4", ("copy", "copy"))


@pytest.mark.parametrize(("seed", "error"), [(20, "unreadable"), (1, "changed"), (4, "changed")])
def test_a_wrong_clock_does_not_stop_the_look(clip: Clip, seed: int, error: str) -> None:
    film = wrong_bytes(clip("vcd.mpg"), seed)
    p, out = video_tools.probe(film, "mpeg"), film.with_name("work.mp4")
    with pytest.raises(VideoError, match=error):
        video_tools.remux(film, out, p, Plan("mp4"), to_look=True)
    assert video_tools.remux(film, out, p, Plan("mp4"), to_look=True, count=True) is False
    assert 7500 < video_tools.duration_ms(out) <= 8500
    copy = ["-map", "0:V:0", "-c", "copy"]
    md5s = [
        [md5 for *_, md5 in frame_md5(source(path, kind), *copy)]
        for path, kind in ((film, "mpeg"), (out, "mov"))
    ]
    assert md5s[0] == md5s[1]


def test_a_film_with_a_stretched_clock_leaves_as_it_is(clip: Clip) -> None:
    """Equal packets, but 13 s for 8 s of film."""
    film = wrong_bytes(clip("vcd.mpg"), 4)
    p, out = video_tools.probe(film, "mpeg"), film.with_name("work.mp4")
    with pytest.raises(VideoError, match="unsure"):
        video_tools.remux(film, out, p, video_tools.plan(p))
    assert not out.exists()


def test_a_film_of_fewer_pictures_than_its_rate_says_is_no_doubt(clip: Clip) -> None:
    """As on an NTSC DVD made from cinema film: 25 pictures a second, 29.97 in every header."""
    film = clip("dvd_ac3.vob")
    b, start, n = bytearray(film.read_bytes()), bytes.fromhex("000001b3"), 0
    while (n := b.find(start, n + 1)) >= 0:
        b[n + 7] = b[n + 7] & 0xF0 | 4
    film.write_bytes(b)
    out, p, _ = remuxed(film)
    assert out.exists() and p.rate == pytest.approx(29.97, abs=0.01)


def test_a_slide_show_keeps_its_clock(clip: Clip) -> None:
    """3 pictures in 6 s: the music shows that the clock is right."""
    show = slide_show(clip("dvd_ac3.vob"))
    out, p, plan = remuxed(show)
    assert plan == Plan("mp4", ("copy",)) and p.rate == 25
    assert 5500 < video_tools.duration_ms(out) < 6500
    assert video_tools.remux(show, out, p, Plan("mp4"), to_look=True)
    assert video_tools.duration_ms(out) > 4000


def test_a_slide_show_whose_music_ends_early(clip: Clip) -> None:
    """Nothing shows that the clock is right: the original leaves, but we look by its clock."""
    show = slide_show(clip("dvd_ac3.vob"), sound=0.4)
    p, out = video_tools.probe(show, "mpeg"), show.with_name("work.mp4")
    with pytest.raises(VideoError, match="unsure"):
        video_tools.remux(show, out, p, video_tools.plan(p))
    assert video_tools.remux(show, out, p, Plan("mp4"), to_look=True) is False
    assert video_tools.duration_ms(out) > 4000


@pytest.mark.parametrize("code", ["timeout", "unreadable", "no_memory"])
def test_a_count_that_fails_leaves_nothing_out(
    clip: Clip, monkeypatch: pytest.MonkeyPatch, code: Any
) -> None:
    """A large hole takes long to read through."""
    film = wrong_bytes(clip("vcd.mpg"), 526)
    ffprobe, limits = video_tools.run, []

    def run(tool: Any, args: list[str], **limit: Any) -> str:
        if "-count_packets" in args:
            limits.append(limit["seconds"])
            raise VideoError(code)
        return ffprobe(tool, args, **limit)

    monkeypatch.setattr(video_tools, "run", run)
    p = video_tools.probe(film, "mpeg")
    assert (len(p.audio), p.picture) == (2, None)
    assert limits and limits[0] <= video_tools.PROBE_SECONDS / 3


def test_what_is_no_video() -> None:
    assert video_tools.demuxer(b"Dear diary, " * 400, ".vob") is None
    assert video_tools.demuxer(b"PK\x03\x04" + bytes(4000), ".mpg") is None
    assert video_tools.demuxer(b"", ".vob") is None
    # a first sector that could not be read: only then the name counts
    assert video_tools.demuxer(bytes(4096), ".VOB") == "mpeg"
    assert video_tools.demuxer(bytes(4096), ".mts") == "mpegts"
    assert video_tools.demuxer(bytes(4096), ".avi") is None


@pytest.mark.parametrize("name", REMUXED)
def test_a_remux_keeps_every_picture_and_sound(clip: Clip, name: str) -> None:
    path = clip(name)
    out, p, _ = remuxed(path)
    assert not out.with_name(f"{out.name}.part").exists()
    old, new = source(path, p.demuxer), source(out, "mov")

    copy = ["-map", "0:V:0", "-map", "0:a?", "-c", "copy"]
    # packed B-frames: two pictures in one packet become two packets
    unpack = ["-bsf:v", "mpeg4_unpack_bframes"] if p.codec == "mpeg4" else []
    lists = [
        [[md5 for n, _, md5 in rows if n == i and md5 != EMPTY] for i in (0, 1)]
        for rows in (frame_md5(old, *copy, *unpack), frame_md5(new, *copy))
    ]
    (v0, a0), (v1, a1) = lists
    if p.codec == "h264":  # start codes became lengths
        assert len(v0) == len(v1) > 60
    else:
        assert v0 == v1 != []
    if name == "dvd_damaged.vob":  # starts in the middle of a sound frame, which no player can use
        a0 = a0[1:]
    if not p.audio[0].codec.startswith(("pcm", "adpcm")):  # those are cut into other packets
        assert a0 == a1 != []

    decode = ["-map", "0:V:0", "-fps_mode", "passthrough"]
    a, b = [[md5 for _, _, md5 in frame_md5(of, *decode)] for of in (old, new)]
    assert len(a) >= 60
    assert a == b
    samples = ["-map", "0:a", "-c:a", "pcm_s24le", "-f", "streamhash", "-hash", "md5", "-"]
    assert ffmpeg(*old, *samples) == ffmpeg(*new, *samples) != ""

    if name == "dvd_damaged.vob":  # ffprobe is wrong about its start: compare each packet
        was = {md5: at for _, at, md5 in frame_md5(old, *copy) if at >= 0}
        moved = [at - was[md5] for _, at, md5 in frame_md5(new, *copy) if md5 in was]
        assert len(moved) > 200
        assert max(moved) - min(moved) <= 0.01
    else:
        assert abs(sound_after_picture(old) - sound_after_picture(new)) <= 0.01
    if name != "xvid_packed.avi":  # its AVI marks empty packets as key frames
        shown = next(r for r in frame_md5(new, *decode) if r[1] >= 3 - 1e-3)
        jumped = frame_md5(["-ss", "3", *new], *decode, "-frames:v", "1")[0]
        assert jumped[2] == shown[2]


def test_a_title_of_three_recordings_is_seen_to_its_end(clip: Clip, tmp_path: Path) -> None:
    out, p, _ = remuxed(clip("title.vob"))
    length = video_tools.duration_ms(out)
    assert abs(length - 10_000) <= 200
    (folder(tmp_path) / "slice-99.jpg").write_text("of a run that was killed")
    found = video_tools.frames(out, "mov", 0, 120, folder(tmp_path), p.codec)
    assert 99 not in dict(found)
    assert found[0][0] < 1000
    assert length - 3000 < found[-1][0] < length
    assert all(1900 <= b - a <= 3000 for (a, _), (b, _) in pairwise(found))


def test_picture_and_sound_stay_together_over_a_clock_restart(clip: Clip) -> None:
    """Each of the three recordings is moved as one piece, up to the place where it lay."""
    out, _, _ = remuxed(clip("title.vob"))
    rows = {k: frame_md5(source(out, "mov"), "-map", f"0:{k}:0", "-c", "copy") for k in "va"}
    begins, starts = {"v": 0, "a": 0}, []
    for n in (1, 2, 3):
        alone = source(clip(f"title_{n}.vob"), "mpeg")
        moved = {}
        for k in "va":
            own = frame_md5(alone, "-map", f"0:{k}:0", "-c", "copy")
            there = rows[k][begins[k] : begins[k] + len(own)]
            assert [r[2] for r in there] == [r[2] for r in own]
            begins[k] += len(own)
            moved[k] = [b[1] - a[1] for a, b in zip(own, there, strict=True) if a[1] >= 0]
            assert max(moved[k]) - min(moved[k]) <= 0.002
        assert abs(moved["v"][0] - moved["a"][0]) <= 0.01
        starts.append(moved["v"][0])
    assert begins == {k: len(r) for k, r in rows.items()}
    assert 3.9 < starts[1] - starts[0] < 4.2 and 2.9 < starts[2] - starts[1] < 3.2


def test_the_picture_alone(clip: Clip) -> None:
    """For a title whose sound no MP4 or MOV can hold."""
    path = clip("dvd_ac3.vob")
    out = path.with_name("work.mp4")
    video_tools.remux(path, out, video_tools.probe(path, "mpeg"), Plan("mp4"))
    p = video_tools.probe(out, "mov")
    assert (p.codec, p.audio) == ("mpeg2video", ())


def folder(tmp_path: Path) -> Path:
    path = tmp_path / "frames"
    path.mkdir(exist_ok=True)
    return path


@pytest.mark.parametrize("name", [n for n in CLIPS if not n.endswith((".vob", ".mts", ".mpg"))])
def test_frames_in_slices(clip: Clip, tmp_path: Path, name: str) -> None:
    """Two slices of an original: each frame is the one shown at its time, with square pixels."""
    path = clip(name)
    kind, codec, _ = CLIPS[name]
    first = video_tools.frames(path, kind, 0, 2, folder(tmp_path), codec)
    then = video_tools.frames(path, kind, 2000, 120, folder(tmp_path), codec)
    times = [at for at, _ in first + then]
    assert times[0] <= 160 and times[len(first)] >= 2000
    assert times == sorted(set(times))
    assert video_tools.duration_ms(path) - 3000 < times[-1]
    assert all(jpeg.read_bytes()[:2] == b"\xff\xd8" for _, jpeg in first + then)
    with pytest.raises(VideoError, match="unreadable"):  # past the end
        video_tools.frames(path, kind, 3_600_000, 120, folder(tmp_path), codec)


def test_frames_have_square_pixels(clip: Clip, tmp_path: Path) -> None:
    import pyvips

    ((_, jpeg), *_) = video_tools.frames(clip("dv.dv"), "dv", 0, 2, folder(tmp_path), "dvvideo")
    image = pyvips.Image.new_from_file(str(jpeg))
    assert (image.width, image.height) == (768, 576)


@pytest.mark.parametrize(
    ("p", "leaves"),
    [
        (("avi", "mpeg4", Audio("mp3", 11025, 24)), Plan("mov", ("copy",))),
        (("avi", "mjpeg", Audio("pcm_u8", 8000, 24)), Plan("mov", ("copy",))),
        (("mpeg", "mpeg2video", Audio("pcm_dvd", 48000, 24)), Plan("mov", ("pcm_s24be",))),
        (("avi", "msmpeg4v3", Audio("wmav2", 44100, 24)), Plan("original")),
        (("mpeg", "mpeg2video", Audio("dts", 48000, 24)), Plan("original")),
        (
            ("mpeg", "mpeg2video", Audio("ac3", 0, 24)),
            Plan("original"),
        ),  # unreadable
        (("matroska", "vp9", Audio("opus", 48000, 24)), Plan("original")),
    ],
)
def test_plans_without_a_clip(p: tuple[str, str, Audio], leaves: Plan) -> None:
    kind, codec, audio = p
    assert (
        video_tools.plan(Probe(kind, codec, 720, 576, 1.0, True, (audio,), False, True)) == leaves
    )


# --- a finished file is checked, not believed ---


@pytest.mark.parametrize("name", ["dvd_ac3.vob", "avchd.mts", "dvd_lpcm16.vob"])
@pytest.mark.parametrize("kind", ["v", "a"])
def test_a_remux_that_lost_a_packet_is_no_file(
    clip: Clip, monkeypatch: pytest.MonkeyPatch, name: str, kind: str
) -> None:
    path = clip(name)
    real = video_tools._run

    def lossy(tool: Any, args: list[str], **limits: Any) -> str:
        """ffmpeg says all is well, but the last packet of picture or sound is missing."""
        answer = real(tool, args, **limits)
        if "-progress" in args:
            (part,) = path.parent.glob("work.*.part")
            whole = source(part, "mov")
            n = len(frame_md5(whole, "-map", f"0:{kind}:0", "-c", "copy"))
            cut = ["-map", "0", "-c", "copy", f"-frames:{kind}", str(n - 1), "-f", "mov"]
            ffmpeg(*whole, *cut, str(path.with_name("cut")))
            path.with_name("cut").replace(part)
        return answer

    monkeypatch.setattr(video_tools, "_run", lossy)
    with pytest.raises(VideoError, match="changed"):
        remuxed(path)
    assert [f.name for f in path.parent.iterdir() if f.name.startswith("work")] == []


@pytest.mark.parametrize("name", REMUXED)
@pytest.mark.parametrize("again", [False, True])
def test_a_source_that_was_not_read_to_its_end(
    clip: Clip, monkeypatch: pytest.MonkeyPatch, name: str, again: bool
) -> None:
    """A read error is an end of file to ffmpeg: exit 0, and file and hashes agree. The test gives
    the first run a shortened copy, and `again` the second one too, as a broken disk would."""
    path = clip(name)
    short = path.with_name(f"short{path.suffix}")
    short.write_bytes(path.read_bytes()[: path.stat().st_size * 2 // 3])
    real, asked = video_tools._run, []

    def broken(tool: Any, args: list[str], **limits: Any) -> tuple[str, str]:
        if (at := f"file:{path}") in args:
            asked.append(tool)
            if "-progress" in args or (again and "-show_entries" in args):
                args = [f"file:{short}" if a == at else a for a in args]
        return real(tool, args, **limits)

    kind = CLIPS[name][0]
    p = video_tools.probe(path, kind)
    monkeypatch.setattr(video_tools, "_run", broken)
    # both readings alike: the disk gives the rest now, so only the original is certain
    with pytest.raises(VideoError, match="unsure" if again else "changed"):
        video_tools.remux(path, path.with_name("work.out"), p, video_tools.plan(p))
    assert asked[:2] == ["ffmpeg", "ffprobe"]
    assert [f.name for f in path.parent.iterdir() if f.name.startswith("work")] == []


@pytest.mark.skipif(shutil.which("strace") is None, reason="strace makes the read errors")
@pytest.mark.parametrize("name", REMUXED)
def test_a_disk_that_fails(clip: Clip, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    path = clip(name)
    p = video_tools.probe(path, CLIPS[name][0])
    real = video_tools._limited
    fail = ["strace", "-f", "-qq", "-o", "/dev/null", "-P", str(path), "-e", "trace=read"]
    fail += ["-e", "inject=read:error=EIO:when=3+"]
    monkeypatch.setattr(video_tools, "_limited", lambda *a: [*fail, *real(*a)])
    monkeypatch.setattr(video_tools, "MEMORY", 1 << 34)
    with pytest.raises(VideoError, match="unreadable"):
        video_tools.remux(path, path.with_name("work.out"), p, video_tools.plan(p))
    assert not path.with_name("work.out").exists()


OPENDML = b"".join(
    k + struct.pack("<I", 200_001) + bytes([7]) * 200_002 for k in (b"ix00", b"ix01")
)


@pytest.mark.parametrize("name", REMUXED)
@pytest.mark.parametrize(
    ("rest", "whole"),
    [
        (b"x" * 100 + bytes(3 << 20), True),  # zeros where the disc gave nothing
        (b"x" * 8_000, True),
        (b"\xff" * (2 << 20), False),
        (OPENDML, None),  # an index, in an AVI
    ],
)
def test_what_may_follow_the_last_packet(
    clip: Clip, name: str, rest: bytes, whole: bool | None
) -> None:
    """Not much that nobody has looked at: then the original is exported, and the remux is good
    enough to look at."""
    path = clip(name)
    if name == "dv.dv":  # takes whatever is as long as a picture, and nothing shorter
        whole = len(rest) >= 144_000
    with path.open("ab") as f:
        f.write(rest)
    if whole is None:
        whole = name.endswith(".avi")
    if whole:
        assert remuxed(path)[0].exists()
        return
    p = video_tools.probe(path, CLIPS[name][0])
    plan, out = video_tools.plan(p), path.with_name("work.out")
    with pytest.raises(VideoError, match="unsure"):
        video_tools.remux(path, out, p, plan)
    assert not out.exists()
    assert video_tools.remux(path, out, p, plan, to_look=True) is False
    assert video_tools.duration_ms(out) > 2900


def test_a_sound_that_starts_late_is_not_lost(clip: Clip) -> None:
    """After the 50 MB that are looked at first; and not at the very end, which is looked at too."""
    raw = clip("dvd_ac3.vob").read_bytes()
    sectors = [raw[i : i + 2048] for i in range(0, len(raw), 2048)]
    mute = b"".join(bytes(2048) if b"\0\0\1\xbd" in s[:64] else s for s in sectors)
    path = clip("dvd_ac3.vob")
    path.write_bytes(mute * ((56 << 20) // len(raw)) + raw + mute * 12)
    p = video_tools.probe(path, "mpeg")
    assert p.audio == ()
    out = path.with_name("work.mp4")
    assert video_tools.remux(path, out, p, video_tools.plan(p), to_look=True) is False


def test_a_second_picture_stream_is_not_lost(clip: Clip) -> None:
    path = clip("avchd.mts")
    two = path.with_name("two.mts")
    ffmpeg(*source(path, "mpegts"), *("-map", "0:v", "-map", "0:v", "-map", "0:a", "-c", "copy"),
           *("-f", "mpegts", str(two)))  # fmt: skip
    p = video_tools.probe(two, "mpegts")
    with pytest.raises(VideoError, match="unsure"):
        video_tools.remux(two, path.with_name("work.mp4"), p, video_tools.plan(p))


def test_a_cover_is_no_second_picture_stream(clip: Clip) -> None:
    path = clip("h264_aac.mp4")
    covered = path.with_name("covered.mp4")
    ffmpeg("-i", str(path), *("-map", "0", "-map", "0:v", "-c", "copy", "-c:v:1", "mjpeg"),
           *("-strict", "unofficial", "-frames:v:1", "1", "-disposition:v:1", "attached_pic"),
           *("-f", "mp4", str(covered)))  # fmt: skip
    shown = ffmpeg("-show_entries", "stream_disposition=attached_pic", str(covered), tool="ffprobe")
    assert "attached_pic=1" in shown
    p = video_tools.probe(covered, "mov")
    assert video_tools.remux(covered, path.with_name("work.mp4"), p, video_tools.plan(p))


@pytest.mark.parametrize("name", ["avchd.mts", "dvd_ac3.vob", "divx3.avi"])
def test_what_follows_a_large_hole_is_there(clip: Clip, name: str) -> None:
    path = clip(name)
    data = path.read_bytes()
    middle = len(data) // 2 // 6144 * 6144  # whole sectors and whole packets
    path.write_bytes(data[: middle - 6144] + bytes(100 * 6144) + data[middle + 6144 :])
    out, p, _ = remuxed(path)
    if name != "divx3.avi":  # its index is wrong now, and the pictures after the hole have no time
        assert video_tools.duration_ms(out) > 5000
    assert out.stat().st_size > 0.8 * len(data) * (0.7 if name == "avchd.mts" else 0.9)
    assert p.audio


def test_a_full_disk_leaves_no_file(clip: Clip, monkeypatch: pytest.MonkeyPatch) -> None:
    path = clip("dvd_ac3.vob")
    real = video_tools._run
    small = lambda tool, args, **kw: real(tool, args, **kw | {"out_bytes": 50_000})  # noqa: E731
    monkeypatch.setattr(video_tools, "_run", small)
    with pytest.raises(VideoError, match="no_space"):
        remuxed(path)
    assert [f.name for f in path.parent.iterdir() if f.name.startswith("work")] == []


def test_no_space_left_on_the_device(clip: Clip, tmp_path: Path) -> None:
    args = ["-nostdin", "-v", "error", "-y", *source(clip("dvd_ac3.vob"), "mpeg"), "-c", "copy"]
    args += ["-f", "mpegts", "/dev/full"]
    with pytest.raises(VideoError, match="no_space"):
        video_tools.run("ffmpeg", args, seconds=20, out_bytes=1 << 20, cwd=tmp_path)


# --- hostile files ---


@pytest.fixture
def listener() -> Iterator[tuple[int, list[str]]]:
    asked: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_error(404)

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port, asked
    server.shutdown()
    server.server_close()


ALL_DEMUXERS = ("mpeg", "mpegvideo", "mpegts", "avi", "mov", "matroska", "asf", "dv")


@pytest.mark.parametrize("ext", [".vob", ".mpg"])
def test_a_list_of_addresses_opens_nothing(
    clip: Clip, tmp_path: Path, listener: tuple[int, list[str]], ext: str
) -> None:
    clip("wmv2.wmv")  # only for its skip
    port, asked = listener
    path = tmp_path / f"list{ext}"
    if ext == ".vob":
        path.write_text(f"#EXTM3U\n#EXTINF:10,\nhttp://127.0.0.1:{port}/a.ts\n#EXT-X-ENDLIST\n")
    else:
        path.write_text("v=0\no=- 0 0 IN IP4 127.0.0.1\ns=x\nc=IN IP4 127.0.0.1\nt=0 0\n"
                        "m=video 5004 RTP/AVP 96\na=rtpmap:96 H264/90000\n")  # fmt: skip
    assert video_tools.demuxer(path.read_bytes(), ext) is None
    for kind in ALL_DEMUXERS:  # also when it is taken for a video
        with pytest.raises(VideoError):
            video_tools.probe(path, kind)
        p = Probe(kind, "mpeg2video", 720, 576, 1.0, True, (), False, False)
        with pytest.raises(VideoError):
            video_tools.remux(path, tmp_path / "out.mp4", p, Plan("mp4"))
    assert not (tmp_path / "out.mp4").exists()
    assert asked == []


@pytest.mark.parametrize("cpus", [1, 64])
def test_the_largest_picture_on_a_host_with_many_processors(
    clip: Clip, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cpus: int
) -> None:
    """ffmpeg would start a thread with its own buffers for each processor."""
    monkeypatch.setattr(video_tools, "FFMPEG", [*video_tools.FFMPEG, "-cpucount", str(cpus)])
    found = video_tools.frames(clip("uhd.mp4"), "mov", 0, 120, folder(tmp_path), "h264")
    assert [at for at, _ in found] == [0, 2000, 4000]


@pytest.mark.parametrize("name", ["uhd.mp4", "title.vob"])
def test_too_little_memory_is_not_the_files_fault(
    clip: Clip, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    path, (kind, codec, _) = clip(name), CLIPS[name]
    p = video_tools.probe(path, kind)
    for mb in (30, 45, 80):
        monkeypatch.setattr(video_tools, "MEMORY", mb << 20)
        with pytest.raises(VideoError, match="no_memory"):
            video_tools.frames(path, kind, 0, 120, folder(tmp_path), codec)
    monkeypatch.setattr(video_tools, "MEMORY", 45 << 20)
    with pytest.raises(VideoError, match="no_memory"):
        video_tools.remux(path, tmp_path / "out.mp4", p, Plan("mp4", ("copy",) * len(p.audio)))


def test_why_it_was_killed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """By the system, which had no memory left, or by the limit of processor time."""
    monkeypatch.setenv("IMMASCAN_FFMPEG_DIR", str(tmp_path))
    tool = tmp_path / "ffmpeg"
    timer = threading.Timer
    monkeypatch.setattr(threading, "Timer", lambda s, f: timer(s + 60, f))
    for script, code in (
        ("kill -9 $$", "no_memory"),
        ("while :; do :; done", "timeout"),
        ("echo 'Error during demuxing: Input/output error' >&2", "unreadable"),
        ("echo 'Error opening output: Cannot allocate memory' >&2; exit 244", "no_memory"),
        ("exit 1", "unreadable"),
    ):
        tool.write_text(f"#!/bin/sh\n{script}\n")
        tool.chmod(0o755)
        with pytest.raises(VideoError) as e:
            video_tools.run("ffmpeg", [], seconds=1, out_bytes=0, cwd=tmp_path)
        assert e.value.code == code, script


def test_a_huge_picture(clip: Clip, tmp_path: Path) -> None:
    """An AVI that says 16000x16000, and whose JPEGs say so too."""
    data = bytearray(clip("mjpeg_adpcm.avi").read_bytes())
    sizes = ((160, 120), (16000, 16000))
    old_avi, new_avi = (struct.pack("<II", w, h) for w, h in sizes)
    old_jpeg, new_jpeg = (struct.pack(">HH", h, w) for w, h in sizes)
    assert old_avi in data and old_jpeg in data
    path = tmp_path / "huge.avi"
    path.write_bytes(data.replace(old_avi, new_avi).replace(old_jpeg, new_jpeg))
    start = time.monotonic()
    with pytest.raises(VideoError, match="unreadable"):
        video_tools.probe(path, "avi")
    assert time.monotonic() - start < 5
    with pytest.raises(VideoError, match="unreadable"):
        video_tools.frames(path, "avi", 0, 120, folder(tmp_path), "mjpeg")


def running(word: str) -> list[str]:
    """Command lines of ffmpeg and ffprobe with `word` in them."""
    found = []
    for proc in Path("/proc").glob("[0-9]*/cmdline"):
        with contextlib.suppress(OSError):
            found.append(proc.read_bytes().replace(b"\0", b" ").decode())
    return [c for c in found if word in c and re.search("/ff(mpeg|probe) ", c)]


@pytest.mark.parametrize("fed", [False, True])
def test_a_file_without_an_end(
    clip: Clip, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fed: bool
) -> None:
    video = clip("dvd_ac3.vob").read_bytes()
    pipe = tmp_path / "endless.vob"
    os.mkfifo(pipe)
    done = threading.Event()

    def feed() -> None:
        try:
            with pipe.open("wb") as f:
                while not done.is_set():
                    f.write(video)
        except BrokenPipeError:
            pass

    if fed:
        threading.Thread(target=feed, daemon=True).start()
    args = [
        "-nostdin",
        "-v",
        "error",
        "-f",
        "mpeg",
        "-i",
        str(pipe),
        "-c",
        "copy",
        "-f",
        "null",
        "-",
    ]
    start = time.monotonic()
    with pytest.raises(VideoError, match="timeout"):
        video_tools.run("ffmpeg", args, seconds=1, out_bytes=0, cwd=tmp_path)
    assert time.monotonic() - start < 5
    assert running(str(pipe)) == []
    done.set()


def test_it_ends_with_its_worker(clip: Clip, tmp_path: Path) -> None:
    clip("wmv2.wmv")
    pipe = tmp_path / "endless.vob"
    os.mkfifo(pipe)
    code = "import sys; from pathlib import Path; from immascan_api import video_tools as v; "
    code += "v.probe(Path(sys.argv[1]), 'mpeg')"
    worker = subprocess.Popen([sys.executable, "-c", code, str(pipe)])
    try:
        wait_until(lambda: any("-show_entries" in c for c in running(str(pipe))))
    finally:
        worker.kill()
        worker.wait()
    wait_until(lambda: running(str(pipe)) == [])


def wait_until(check: Callable[[], bool]) -> None:
    end = time.monotonic() + 20
    while not check():
        assert time.monotonic() < end
        time.sleep(0.05)


def test_too_long_an_answer(clip: Clip, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(video_tools, "MAX_ANSWER", 1000)
    args = [*source(clip("dvd_ac3.vob"), "mpeg"), "-f", "framemd5", "-"]
    with pytest.raises(VideoError, match="unreadable"):
        video_tools.run("ffmpeg", args, seconds=20, out_bytes=0, cwd=tmp_path)


def test_the_limits_are_set(clip: Clip, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clip("wmv2.wmv")
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "ffprobe").write_text(
        "#!/bin/sh\ncat /proc/self/limits; nice; env; ps -o pgid= -p $$; echo $$"
    )
    (tools / "ffprobe").chmod(0o755)
    monkeypatch.setenv("IMMASCAN_FFMPEG_DIR", str(tools))
    monkeypatch.setenv("SECRET", "x")
    out = video_tools.run("ffprobe", [], seconds=7.2, out_bytes=1234, cwd=tmp_path)
    limits = {"address space": 1 << 30, "cpu time": 8, "core file size": 0, "file size": 1234}
    for name, value in limits.items():
        assert re.search(rf"^Max {name} +{value} +{value} ", out, re.M), name
    lines = out.split()
    assert lines[-1] == lines[-2]  # its own process group
    assert "10" in out.splitlines() and "SECRET" not in out


def test_a_video_from_a_damaged_header(clip: Clip) -> None:
    path = clip("h264_aac.mp4")
    path.write_bytes(path.read_bytes()[:20_000])  # the table of contents is at the end
    with pytest.raises(VideoError, match="unreadable"):
        video_tools.probe(path, "mov")
    with pytest.raises(VideoError, match="unreadable"):
        video_tools.duration_ms(path)


def test_random_damage(clip: Clip, tmp_path: Path) -> None:
    """An answer or a VideoError, nothing else."""
    rng = random.Random(37)
    for name in ("dvd_ac3.vob", "xvid_packed.avi", "avchd.mts", "h264_aac.mp4", "divx3.avi") * 2:
        kind, codec, _ = CLIPS[name]
        path = clip(name)
        data = bytearray(path.read_bytes())
        for _ in range(200):
            data[rng.randrange(len(data))] = rng.randrange(256)
        path.write_bytes(data)
        with contextlib.suppress(VideoError):
            p = video_tools.probe(path, kind)
            if (plan := video_tools.plan(p)).export_as != "original":
                video_tools.remux(path, tmp_path / "out", p, plan)
        with contextlib.suppress(VideoError):
            video_tools.frames(path, kind, 0, 120, folder(tmp_path), codec)
