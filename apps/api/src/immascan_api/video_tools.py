"""Our own ffmpeg and ffprobe (LGPL: as subprocesses only; docker/build-ffmpeg.sh): the only module
that starts them. The files come from a stranger's disc, so the demuxer is always named by `demuxer`
and never guessed by ffmpeg, no name from a disc is an argument, and every call is bounded in time,
memory and output. ffmpeg's word is not enough for a finished file: `remux` compares the packets
and looks for itself whether the source was read to its end."""

import contextlib
import json
import logging
import math
import os
import re
import signal
import subprocess
import threading
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from itertools import islice, zip_longest
from pathlib import Path
from typing import IO, Any, Literal

from immascan_api import lowmem
from immascan_api.config import Settings
from immascan_api.jobs import JobError

logger = logging.getLogger(__name__)

type Tool = Literal["ffmpeg", "ffprobe"]
type Container = Literal["mp4", "mov"]
# no_memory is never the file's fault: it can be tried again
# unsure: a remux might leave something out, so the original is what leaves ImmaScan
type Code = Literal[
    "not_video", "unreadable", "too_large", "timeout", "no_space", "no_memory", "changed", "unsure"
]

MEMORY = 1 << 30  # address space; a normal title needs 104 MB of memory
MAX_PIXELS = 9_000_000  # 4K video has 8.3 million
# of stdout: more is an error; of stderr: the end is kept
MAX_ANSWER, MAX_LOG = 8 << 20, 64 << 10
PROBE_SECONDS, COUNT_SECONDS, FRAMES_SECONDS = 60, 15, 300
MAX_DURATION_MS = 48 * 3600 * 1000  # what a header says; ours to believe or not
FRAME_EVERY = 1.9  # s: one frame in 2 s, also where the key frames are not exactly that far apart
HEAD = 4096  # bytes `demuxer` wants to see

MPEG_EXTS = {".vob", ".mpg", ".mpeg", ".vro", ".m2p", ".mpe", ".mod", ".evo"}
TS_EXTS = {".mts", ".m2ts", ".ts", ".m2t", ".tod", ".tp", ".trp"}
# their streams appear while reading: sound that starts late is only found by a long look (103 MB of
# memory). Probe and remux must look equally far, or the remux would leave that sound out.
LONG_LOOK = ("-probesize", "50M", "-analyzeduration", "100M")
LONG = ("mpeg", "mpegts")

MP4_VIDEO = {"mpeg1video", "mpeg2video", "mpeg4", "h264", "hevc"}
MOV_VIDEO = MP4_VIDEO | {"dvvideo", "mjpeg", "msmpeg4v3", "h263"}
MP4_AUDIO = {"ac3", "eac3", "mp2", "mp3", "aac"}
MOV_AUDIO = MP4_AUDIO | {
    "pcm_u8", "pcm_mulaw", "pcm_alaw", "pcm_s16le", "pcm_s16be", "pcm_s24le", "pcm_s24be",
    "amr_nb", "amr_wb",
}  # fmt: skip
# key frames alone are close enough together in these, and decoding only them is much faster
KEY_FRAMES = {"mpeg1video", "mpeg2video", "h264", "hevc"}


class VideoError(Exception):
    def __init__(self, code: Code, log: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.log = log  # ffmpeg's own words, for deciding here; never shown or logged


@dataclass(frozen=True)
class Audio:
    codec: str
    rate: int  # 0: unknown
    bits: int  # 16 or 24, of the unpacked samples


@dataclass(frozen=True)
class Probe:
    """The first picture stream and every sound stream. Its duration: `duration_ms`."""

    demuxer: str
    codec: str
    width: int  # as stored
    height: int
    aspect: float  # width of a pixel over its height
    interlaced: bool
    audio: tuple[Audio, ...]
    subtitles: bool
    quicktime: bool  # a .mov, for the demuxer `mov` (else MP4, M4V, 3GP)
    # its stream id, where other streams were left out because wrong bytes seem to have made them
    picture: str | None = None
    rate: float = 0  # pictures a second as the file says; 0: unknown


@dataclass(frozen=True)
class Plan:
    """How a video leaves ImmaScan. `original` goes with a sidecar. A video whose demuxer is `mov`
    is an MP4 or MOV already and needs no `remux`."""

    export_as: Literal["mp4", "mov", "original"]
    audio: tuple[str, ...] = ()  # encoder per sound stream: copy, or the PCM it is unpacked to


def demuxer(head: bytes, ext: str) -> str | None:
    """ffmpeg's demuxer for a file that starts with `head` (HEAD bytes); None: no video we know. The
    extension only counts when the first sector is zeros (it could not be read)."""
    ext = ext.lower()
    if head and not head[:2048].strip(b"\0"):
        return "mpeg" if ext in MPEG_EXTS else "mpegts" if ext in TS_EXTS else None
    if head.startswith(b"\0\0\x01\xba") or (head[:4] == b"RIFF" and head[8:12] == b"CDXA"):
        return "mpeg"
    if head.startswith(b"\0\0\x01\xb3"):
        return "mpegvideo"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    if head[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"):
        return "mov"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "matroska"
    if head.startswith(bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")):
        return "asf"
    if head.startswith(b"\x1f\x07\x00") and len(head) > 3 and head[3] & 0x7F == 0x3F:
        return "dv"
    for first, size in ((0, 188), (4, 192)):  # broadcast, camera
        if head[first : first + 5 * size : size] == b"\x47" * 5:
            return "mpegts"
    return None


def _limited(tool: Tool, seconds: float, out_bytes: int) -> list[str]:
    """The command up to ffmpeg's own arguments. util-linux sets the limits before ffmpeg runs (a
    preexec_fn is not safe with threads); setpriv: it ends with the worker that waits for it."""
    path = Settings.from_env().ffmpeg_dir / tool
    if not os.access(path, os.X_OK):
        raise JobError("ffmpeg_missing")
    return [
        *("setpriv", "--pdeathsig", "KILL", "nice", "-n", "10"),
        *("prlimit", f"--as={MEMORY}", "--core=0", f"--cpu={math.ceil(seconds)}"),
        *(f"--fsize={out_bytes}", "--", str(path)),
    ]


DEMUXING = "Error during demuxing: "
NO_MEMORY = re.compile("Cannot allocate memory|Resource temporarily unavailable|failed to map")


def run(tool: Tool, args: list[str], *, seconds: float, out_bytes: int, cwd: Path) -> str:
    """Its answer (stdout). `out_bytes` is the limit of each file it writes."""
    return _run(tool, args, seconds=seconds, out_bytes=out_bytes, cwd=cwd)[0]


def _run(
    tool: Tool,
    args: list[str],
    *,
    seconds: float,
    out_bytes: int,
    cwd: Path,
    line: Callable[[bytes], object] | None = None,
) -> tuple[str, str]:
    """`run` with ffmpeg's log. `line` gets a long answer line by line, and none is returned."""
    pipe = subprocess.PIPE
    answer, log = bytearray(), bytearray()

    def drain(stream: IO[bytes]) -> None:
        while piece := stream.read1(1 << 16):  # type: ignore[attr-defined]
            log.extend(piece)
            del log[:-MAX_LOG]

    stopped = threading.Event()

    def stop() -> None:
        stopped.set()
        kill()

    def kill() -> None:
        if proc.returncode is None:  # once it is waited for, its number may be another's
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)

    with subprocess.Popen(
        [*_limited(tool, seconds, out_bytes), *args],
        stdin=subprocess.DEVNULL, stdout=pipe, stderr=pipe, cwd=cwd, process_group=0,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "MALLOC_ARENA_MAX": "2"},
    ) as proc:  # fmt: skip
        assert proc.stdout is not None and proc.stderr is not None
        late = threading.Timer(seconds, stop)
        errors = threading.Thread(target=drain, args=(proc.stderr,))
        try:
            late.start()
            errors.start()
            while (piece := proc.stdout.read1(1 << 16)) and len(answer) <= MAX_ANSWER:  # type: ignore[attr-defined]
                answer += piece
                if line:
                    *lines, answer = answer.split(b"\n")
                    for each in lines:
                        line(bytes(each))
            if len(answer) > MAX_ANSWER:
                kill()
            errors.join()
            # wait first and reap then: until it is reaped, its number is not another's
            os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
            late.cancel()
            _, status, used = os.wait4(proc.pid, 0)
            code = proc.returncode = os.waitstatus_to_exitcode(status)
        finally:
            late.cancel()
            kill()
    words = log.decode("utf-8", "replace")
    if len(answer) > MAX_ANSWER:
        raise VideoError("unreadable", words)
    if stopped.is_set() or code == -signal.SIGXCPU:
        raise VideoError("timeout", words)
    if code == -signal.SIGKILL:  # the CPU limit; else the system had no memory left
        spent = used.ru_utime + used.ru_stime
        raise VideoError("timeout" if spent > math.ceil(seconds) - 0.5 else "no_memory", words)
    if code == -signal.SIGXFSZ or "No space left on device" in words:
        raise VideoError("no_space", words)
    # ffmpeg takes a read error for the end of the file and exits with 0
    if code or re.search(f"{DEMUXING}(?!Invalid data)", words):
        raise VideoError("no_memory" if NO_MEMORY.search(words) else "unreadable", words)
    return answer.decode("utf-8", "replace"), words


def _input(path: Path, demuxer: str) -> list[str]:
    """The file as ffmpeg's or ffprobe's input: the demuxer named, files only."""
    return [
        *("-protocol_whitelist", "file,pipe", "-max_pixels", str(MAX_PIXELS)),
        *("-threads", "1" if lowmem.active() else "2"),
        *(LONG_LOOK if demuxer in LONG else ()),
        # by itself it takes a hole of more than 64 KB for an error, and ffprobe ends there
        *(("-resync_size", str(2**31 - 1)) if demuxer == "mpegts" else ()),
        *("-f", demuxer, "-i", f"file:{path.absolute()}"),
    ]


# one filter thread: by itself ffmpeg starts one per processor, each with its own memory
FFMPEG = ["-nostdin", "-v", "error", "-filter_threads", "1"]


def _ffprobe(path: Path, demuxer: str, args: list[str], seconds: float = PROBE_SECONDS) -> str:
    args = [*args, *_input(path, demuxer)]
    return run("ffprobe", args, seconds=seconds, out_bytes=0, cwd=path.parent)


def _made_by_wrong_bytes(path: Path, demuxer: str, streams: list[dict[str, Any]]) -> set[str]:
    """The ids of streams with less than 1 % of the packets of the largest one of their kind: a
    wrong byte in a disc's sector gives its content another number. None where that takes too long,
    as through a large hole, or fails: the video is taken all the same."""
    entries = ["-count_packets", "-show_entries", "stream=id,nb_read_packets"]
    # about 6 minutes: a whole DVD would take too long
    args = ["-v", "error", "-of", "json", "-read_intervals", "%+#20000", *entries]
    try:
        counted = json.loads(_ffprobe(path, demuxer, args, COUNT_SECONDS)).get("streams", [])
    except VideoError as e:
        logger.warning("video %s: its packets were not counted: %s", path.parent.name, e.code)
        return set()
    packets = {s.get("id"): int(s.get("nb_read_packets", 0)) for s in counted}
    few = set()
    for kind in ("video", "audio"):
        ids = [s["id"] for s in streams if s.get("codec_type") == kind]
        most = max((packets.get(i, 0) for i in ids), default=0)
        few |= {i for i in ids if packets.get(i, 0) * 100 < most}
    return few


def probe(path: Path, demuxer: str) -> Probe:
    fields = (
        "id,codec_type,codec_name,width,height,sample_aspect_ratio,field_order,sample_rate,sample_fmt"
        ",avg_frame_rate"
        ":stream_disposition=attached_pic:format_tags=major_brand"
    )
    args = ["-v", "error", "-of", "json", "-show_entries", f"stream={fields}"]
    out = _ffprobe(path, demuxer, args)
    found: dict[str, Any] = json.loads(out)
    streams = found.get("streams", [])

    def of(kind: str) -> list[dict[str, Any]]:
        return [s for s in streams if s.get("codec_type") == kind]

    few = set[str]()
    if demuxer == "mpeg" and (len(of("video")) > 1 or len(of("audio")) > 1):
        few = _made_by_wrong_bytes(path, demuxer, streams)
        streams = [s for s in streams if s["id"] not in few]
    pictures = [s for s in of("video") if not s.get("disposition", {}).get("attached_pic")]
    if not pictures:
        raise VideoError("not_video")
    video = pictures[0]
    w, h = video.get("width", 0), video.get("height", 0)
    if w <= 0 or h <= 0 or w * h > MAX_PIXELS:
        raise VideoError("unreadable")
    # "0:1" and no value: unknown
    x, y = map(int, re.findall(r"\d+", video.get("sample_aspect_ratio", "")) or (1, 1))
    shown, in_seconds = map(int, video.get("avg_frame_rate", "0/0").split("/"))
    brand = found.get("format", {}).get("tags", {}).get("major_brand", "qt")
    return Probe(
        demuxer=demuxer,
        codec=video.get("codec_name", "unknown"),
        width=w,
        height=h,
        aspect=x / y if x and y else 1.0,
        interlaced=video.get("field_order") in ("tt", "bb", "tb", "bt"),
        audio=tuple(
            Audio(
                codec=s.get("codec_name", "unknown"),
                rate=int(s.get("sample_rate", 0)),
                bits=16 if s.get("sample_fmt") in ("s16", "s16p") else 24,
            )
            for s in of("audio")
        ),
        subtitles=bool(of("subtitle")),
        quicktime=brand.startswith("qt"),
        picture=video["id"] if few else None,
        rate=shown / in_seconds if in_seconds else 0,
    )


def plan(p: Probe) -> Plan:
    if p.demuxer == "mov":
        return Plan("mov" if p.quicktime else "mp4", ("copy",) * len(p.audio))
    if p.demuxer == "asf" or p.codec not in MOV_VIDEO or not all(a.rate for a in p.audio):
        return Plan("original")
    if p.picture:  # what was left out may be a short sound
        return Plan("original")
    if p.codec in MP4_VIDEO and all(
        # ffmpeg writes MP3 under 16 kHz only into MOV
        a.codec in MP4_AUDIO and not (a.codec == "mp3" and a.rate < 16000)
        for a in p.audio
    ):
        return Plan("mp4", ("copy",) * len(p.audio))
    encoders = []
    for a in p.audio:
        if a.codec in MOV_AUDIO:
            encoders.append("copy")
        elif a.codec in ("pcm_dvd", "pcm_bluray") or a.codec.startswith("adpcm_"):
            encoders.append(f"pcm_s{a.bits}be")
        else:
            return Plan("original")
    return Plan("mov", tuple(encoders))


# picture and sound; V: no cover pictures
COPY = ["-map", "0:V:0", "-map", "0:a?", "-c", "copy"]
VALUE = ["-v", "error", "-of", "default=nw=1:nk=1", "-show_entries"]
NO_TEXTS = ["-map_metadata", "-1", "-map_chapters", "-1"]
# Clocks with wrong bits stop the writing of an MP4 or stretch it: count the pictures instead.
# How far a picture is shown after it was read stays, where it is possible.
# shortcut: what could not be read takes no time, so later pictures seem to be earlier; enough to
# look for faces, sound would need the real clock
_DTS = "if(eq(N,0),0,PREV_OUTDTS+max(1,PREV_OUTDURATION))"
COUNT = ["-bsf:v", f"setts=dts='{_DTS}':pts='{_DTS}+if(between(PTS-DTS,0,1/TB),PTS-DTS,0)'"]
HASHES = ["-f", "streamhash", "-hash", "md5", "pipe:1"]


def _hashes(answer: str) -> list[tuple[str, str]]:
    """(v or a, hash) per stream."""
    return re.findall(r"^\d+,([va]),MD5=([0-9a-f]{32})$", answer, re.M)


def remux(
    src: Path, dst: Path, p: Probe, plan: Plan, *,
    to_look: bool = False, bare: bool = False, count: bool = False,
) -> bool:  # fmt: skip
    """The streams of `src` in an MP4 or MOV, unchanged. `dst` appears only when its packets are
    all those of `src`: whatever goes wrong before leaves nothing. When there may be more in `src`
    it is `unsure`: export the original. With `to_look` (never for an export) `dst` is then what
    could be read, and the answer False. A plan without sound for a video that has some gives the
    picture alone: to look through an MPEG-PS or -TS that is exported as it is. `bare`: nothing but
    the streams, no date, place or text of the source. `count` (only to look): the clock of `src` is
    wrong, its pictures are counted; the answer is False."""
    assert plan.export_as != "original"
    assert to_look or not (count or p.picture)  # equal packets do not show that a clock is right
    size = src.stat().st_size
    limits: dict[str, Any] = {"seconds": 120 + size / 2e6, "cwd": dst.parent}
    unpacked = any(codec != "copy" for codec in plan.audio)
    streams = [*COPY] if plan.audio or not p.audio else ["-map", "0:V:0", "-c", "copy"]
    if p.picture:
        streams = ["-map", f"0:i:{p.picture}", "-c", "copy"]
    if count:
        streams += COUNT
    if p.codec == "mpeg4":
        streams += ["-bsf:v", "mpeg4_unpack_bframes"]
    for i, (sound, codec) in enumerate(zip(p.audio, plan.audio, strict=bool(plan.audio))):
        streams += [f"-c:a:{i}", codec]
        if sound.codec == "aac":  # from a transport stream each packet has a header, in MP4 none
            streams += [f"-bsf:a:{i}", "aac_adtstoasc"]
    part = dst.with_name(f"{dst.name}.part")
    try:
        answer, log = _run(
            "ffmpeg",
            [
                # verbose: how many packets it has read
                *(*FFMPEG, "-v", "verbose", "-y", "-progress", "pipe:1", *_input(src, p.demuxer)),
                # no track for the time code: a DV tape's makes ffmpeg fail
                *(*streams, "-write_tmcd", "0", *(NO_TEXTS if bare else ())),
                # by an edit list the first picture can be left out when the file is read
                *(("-use_editlist", "0") if count else ()),
                *("-f", plan.export_as, f"file:{part.absolute()}"),
                *(*streams, *HASHES),
            ],
            # adding tables costs little; ADPCM grows four times
            out_bytes=size * (5 if unpacked else 2) + (16 << 20),
            **limits,
        )
        left_out, heard = _left_out(src, p, log, limits)
        if left_out:
            logger.warning("video %s: a remux might leave out %s", src.parent.name, left_out)
            if not to_look:
                raise VideoError("unsure")
        if p.demuxer == "mpeg" and p.rate and not count:
            pictures = int((re.findall(r"^frame= *(\d+)$", answer, re.M) or [0])[-1])
            # of the picture, from the header of the new file; "out_time" ends with a shorter sound
            args = [*VALUE, "stream=duration", "-select_streams", "V:0", *_input(part, "mov")]
            said = run("ffprobe", args, out_bytes=0, **limits)
            length = float((re.findall(r"^\d+\.\d+$", said, re.M) or [0])[0])
            counted = pictures / p.rate
            # wide: cinema film on an NTSC DVD has 24 pictures for 30, and some were not read
            film = 0.6 * counted <= length <= 1.5 * counted
            # a slide show has few pictures, but as much music as its clock says
            if not film and not counted < length <= 1.1 * heard:
                if not to_look:
                    raise VideoError("unsure")
                # counted, a slide show whose music ends early would last a moment
                if length < counted or 0.6 * counted <= heard <= 1.5 * counted:
                    raise VideoError("changed")
                left_out = "a clock that may be wrong"
        want = _hashes(answer)
        got = _hashes(
            run("ffmpeg", [*FFMPEG, *_input(part, "mov"), *COPY, *HASHES], out_bytes=0, **limits)
        )
        if not len(want) == len(got) == 1 + len(plan.audio):
            raise VideoError("changed")
        if p.codec in ("h264", "hevc") and p.demuxer != "matroska":
            # lengths replace the start codes, so only the number of packets can be compared
            written = re.findall(r"^frame= *(\d+)$", answer, re.M)[-1:]
            if written != [str(_packets(part, limits))]:
                raise VideoError("changed")
            want[0] = got[0]
        for i, (a, b) in enumerate(zip(want, got, strict=True)):
            if a != b and not (i and _only_a_torn_start(src, part, p, i - 1, limits)):
                raise VideoError("changed")
        with part.open("rb") as f:
            os.fsync(f.fileno())
        part.replace(dst)
        return not (left_out or count)
    finally:
        part.unlink(missing_ok=True)


def same_packets(a: Path, b: Path) -> None:
    """Raise `changed` unless two files, each an MP4 or MOV, have the same pictures and sound."""
    streams = ["-map", "0:v", "-map", "0:a?", "-c", "copy", *HASHES]
    x, y = (
        run(
            "ffmpeg", [*FFMPEG, *_input(path, "mov"), *streams],
            seconds=120 + path.stat().st_size / 2e6, out_bytes=0, cwd=path.parent,
        )
        for path in (a, b)
    )  # fmt: skip
    if x != y or not _hashes(x):
        raise VideoError("changed")


def _left_out(
    src: Path, p: Probe, log: str, limits: dict[str, Any]
) -> tuple[str | None, float]:  # fmt: skip
    """What of `src` the run that wrote `log` did not take, as far as can be told; None: nothing.
    And the seconds of its longest sound, from its packets and not from its clock.
    The file and the hashes come from the same run, and agree also when a read error cut it short.
    So a second reading must find as much, else `changed`; and the rest behind the last packet is
    read here, which fails where the disk does."""
    used = re.findall(r"Input stream #0:(\d+) \(\w+\): \d+ packets read \((\d+) bytes\)", log)
    kinds: dict[str, set[str]] = {"video": set(), "audio": set()}
    found: Counter[str] = Counter()
    heard: Counter[str] = Counter()  # in microseconds
    streams: set[str] = set()
    end = count = 0

    def line(row: bytes) -> None:
        nonlocal end, count
        section, *values = row.decode("ascii", "replace").split(",")
        if section == "packet":
            kind, stream, length, size, place = values[:5]
            found[stream] += int(size)
            if kind == "audio" and re.fullmatch(r"\d+\.\d+", length):  # N/A
                heard[stream] += round(float(length) * 1e6)
            if kind in kinds:
                kinds[kind].add(stream)
            if place.isdecimal():  # N/A
                end = max(end, int(place) + int(size))
        elif section == "stream":
            streams.add(values[0])
            if values[1] == "1":  # a cover picture; the packets came before
                kinds["video"].discard(values[0])
        elif section == "format":
            count = int(values[0])

    entries = "packet=codec_type,stream_index,duration_time,size,pos"
    entries += ":stream=index:stream_disposition=attached_pic:format=nb_streams"
    args = ["-v", "error", "-of", "csv", "-show_entries", entries, *_input(src, p.demuxer)]
    _run("ffprobe", args, out_bytes=0, line=line, **limits)
    if not used or not end or any(found[stream] != int(size) for stream, size in used):
        raise VideoError("changed")
    sound = max(heard.values(), default=0) / 1e6
    if DEMUXING in log:  # bytes that are no video: junk at the end, or more of it behind a hole
        return "what follows an error", sound
    # ffprobe counts a stream that began after its first look but does not list it; ffmpeg says
    # what it is, if its words are still in the log. Subtitles are left out anyway.
    late = count - len(streams) - len(re.findall(r"New (?:subtitle|data) stream with index", log))
    if late or len(kinds["video"]) > 1 or len(kinds["audio"]) > len(p.audio):
        return "a stream", sound
    rest = 0
    with src.open("rb") as f:
        for _ in range(1000 if p.demuxer == "avi" else 0):  # its indexes
            f.seek(end := end + end % 2)
            name, length = f.read(4), f.read(4)
            if not re.fullmatch(rb"idx1|ix\d\d|JUNK", name):
                break
            end += 8 + int.from_bytes(length, "little")
        f.seek(end)
        while piece := f.read(1 << 20):
            rest += len(piece) - piece.count(0)  # zeros: what a disc did not give
    # frames are cut into sectors, with headers
    much = rest > min(256 << 10, (16 << 10) + src.stat().st_size // 50)
    return "its end" if much else None, sound


def _only_a_torn_start(src: Path, part: Path, p: Probe, i: int, limits: dict[str, Any]) -> bool:
    """Whether sound stream `i` misses only the rest of a sound frame whose start was not read:
    ffmpeg leaves out what comes before the first AC-3 header."""
    if p.audio[i].codec not in ("ac3", "eac3"):
        return False
    lists = []
    try:
        for path, demuxer in ((src, p.demuxer), (part, "mov")):
            lists.append(part.with_name(f"{part.name}.{demuxer}"))
            args = [*FFMPEG, "-y", *_input(path, demuxer), "-map", f"0:a:{i}", "-c", "copy"]
            args += ["-f", "framemd5", f"file:{lists[-1].absolute()}"]
            run("ffmpeg", args, out_bytes=256 << 20, **limits)
        with lists[0].open() as f, lists[1].open() as g:
            old, new = ((ln.split(",")[5] for ln in h if ln[0] != "#") for h in (f, g))
            first = next(new, "")
            return first in islice(old, 2) and all(a == b for a, b in zip_longest(old, new))
    finally:
        for path in lists:
            path.unlink(missing_ok=True)


def _packets(path: Path, limits: dict[str, Any]) -> int:
    """Picture packets that are really in `path`, an MP4 or MOV."""
    args = [*VALUE, "stream=nb_read_packets", "-select_streams", "V:0", "-count_packets"]
    return int(run("ffprobe", [*args, *_input(path, "mov")], out_bytes=0, **limits).strip() or 0)


def duration_ms(path: Path) -> int:
    """Of a remuxed file, or an original that is no MPEG-PS or -TS: ffmpeg looks only at both ends
    of those, which is wrong where the clock restarts."""
    with path.open("rb") as f:
        name = demuxer(f.read(HEAD), path.suffix)
    if name is None:
        raise VideoError("not_video")
    assert name not in LONG
    args = [*VALUE, "format=duration"]
    try:
        ms = round(float(_ffprobe(path, name, args)) * 1000)
    except ValueError, OverflowError:  # N/A
        raise VideoError("unreadable") from None
    if not 0 < ms <= MAX_DURATION_MS:
        raise VideoError("unreadable")
    return ms


def frames(
    src: Path,
    demuxer: str,
    start_ms: int,
    seconds: int,
    dst: Path,
    codec: str,
    picture: str | None = None,
) -> list[tuple[int, Path]]:
    """One frame in 2 s of a slice, deinterlaced and with square pixels: (at_ms, JPEG in `dst`, an
    existing folder). `unreadable` where nothing can be decoded, also behind the end. An
    MPEG-PS or -TS only from 0 (for a first picture): jumps go wrong where the clock restarts."""
    square = "scale=w='if(between(sar,0.25,4),max(2,2*round(iw*sar/2)),iw)':h=ih,setsar=1"
    every = f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,{FRAME_EVERY})'"
    args = [
        *FFMPEG,
        *(("-skip_frame", "nokey") if codec in KEY_FRAMES else ()),
        *("-ss", f"{start_ms}ms", "-t", str(seconds)),
        *_input(src, demuxer),
        *("-map", f"0:i:{picture}" if picture else "0:V:0"),
        *("-vf", f"{every},estdif=mode=frame:deint=interlaced,{square}"),
        *("-fps_mode", "passthrough", "-enc_time_base", "1:1000", "-frame_pts", "1"),
        # a file with a lying clock could select every frame
        *("-frames:v", str(math.ceil(seconds / FRAME_EVERY) + 1)),
        *("-threads", "1", "-c:v", "mjpeg", "-q:v", "3", "-f", "image2", "slice-%d.jpg"),
    ]
    for stale in dst.glob("slice-*.jpg"):  # of a run that was killed
        stale.unlink()
    _, log = _run("ffmpeg", args, seconds=FRAMES_SECONDS, out_bytes=32 << 20, cwd=dst)
    if NO_MEMORY.search(log):  # pictures are missing
        raise VideoError("no_memory", log)
    found = []
    for path in dst.glob("slice-*.jpg"):
        after = int(path.stem.removeprefix("slice-"))
        if after < seconds * 1000:  # packets without a time may run over the end
            found.append((start_ms + after, path.replace(dst / f"{start_ms + after}.jpg")))
        else:
            path.unlink()
    if not found:
        raise VideoError("unreadable", log)
    return sorted(found)
