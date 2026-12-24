"""What the import (`disc_photos`) makes of a video file from a disc (m37). The file stays as it
is; `video_scan` looks through it later."""

import errno
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path

import pyvips

from immascan_api import disc_files, originals, split, video_tools
from immascan_api.decode import Unusable
from immascan_api.models import Video

POSTER_SECONDS = 4  # read for the first poster; a later start would go wrong in an MPEG-PS or -TS


@dataclass(frozen=True)
class Made:
    file: Path
    row: Video  # without `scan_faces`
    shown: tuple[int, int]  # its size with square pixels
    tags: originals.Tags


def make(raw: Path, folder: Path, name: str, sha256: str, whole: bool) -> Made:
    """Moves the copy of a disc's file `name` into `folder`, next to a first poster. Unusable for a
    file that is no video or cannot be opened; what is not its fault raises something else. A video
    that opens is taken, whatever is in it: what we cannot repack is exported as it is."""
    ext = "." + name.rpartition(".")[2].lower()  # as `disc_files` does for its kind
    assert disc_files.KIND.get(ext[1:]) == "video"  # never text of the disc in a path of ours
    try:
        with raw.open("rb") as f:
            head = f.read(video_tools.HEAD)
        demuxer = video_tools.demuxer(head, ext)
        if demuxer is None:
            raise video_tools.VideoError("not_video")
        probe = video_tools.probe(raw, demuxer)
    except video_tools.VideoError as e:
        if e.code == "no_space":
            raise OSError(errno.ENOSPC, "no space for a video") from e
        if e.code in ("no_memory", "timeout"):  # a machine under load: tried again
            raise
        if (
            e.code == "not_video" and ext in disc_files.MAYBE_DATA and whole
        ):  # any other name said that it is one
            size = raw.stat().st_size
            raise Unusable(disc_files.no_video(head, size) or "unknown_data") from e
        raise Unusable("unreadable") from e
    file = folder / f"video-{sha256[:12]}{ext}"
    raw.rename(file)
    aspect = probe.aspect if 0.25 <= probe.aspect <= 4 else 1.0  # as `video_tools.frames` does
    shown = max(2, round(probe.width * aspect)), probe.height
    _poster(file, probe, shown, folder)
    row = Video(
        container=demuxer, video_codec=probe.codec, audio_codecs=[a.codec for a in probe.audio],
        width=probe.width, height=probe.height, interlaced=probe.interlaced,
        export_as=video_tools.plan(probe).export_as, subtitles=probe.subtitles,
    )  # fmt: skip
    return Made(file, row, shown, originals.read_video_tags(file))


def _poster(file: Path, probe: video_tools.Probe, shown: tuple[int, int], folder: Path) -> None:
    """`preview.jpg`: a frame of the first seconds, or grey; `video_scan` finds a better one."""
    side = split.PHOTO_PREVIEW_LONG_SIDE
    frames = folder / "frames"
    frames.mkdir()
    try:
        found = video_tools.frames(
            file, probe.demuxer, 0, POSTER_SECONDS, frames, probe.codec, probe.picture
        )
        img = pyvips.Image.thumbnail(str(found[-1][1]), side, height=side, size="down")
        img = img.colourspace("srgb").copy_memory()
    except (video_tools.VideoError, pyvips.Error) as e:
        if isinstance(e, video_tools.VideoError) and e.code == "no_space":
            raise OSError(errno.ENOSPC, "no space for a poster") from e
        shrink = max(1.0, max(shown) / side)
        w, h = (max(1, round(n / shrink)) for n in shown)
        img = (pyvips.Image.black(w, h, bands=3) + 128).cast("uchar").copy(interpretation="srgb")
    shutil.rmtree(frames)
    img.jpegsave(str(folder / "preview.jpg"), Q=90)


def places(
    sizes: Sequence[int], total: int, same: Callable[[int, int], bool]
) -> list[tuple[int, int]] | None:
    """Where in the joined files of a title set an earlier copy of `total` bytes is: (start, length)
    each. A file of the set that was not found then is not in it. `same`: file i is what the
    earlier copy has from this byte on; asked once for each place where a file can be, and not often
    where files are equal (all zeros): None then, although there may be a way."""
    starts, wrong = [0, *accumulate(sizes)], set[tuple[int, int]]()
    tries = iter(range(3 * len(sizes)))  # each may read a GB; a real title takes one for each file

    def follow(first: int, at: int) -> list[tuple[int, int]] | None:
        if at == total:
            return []
        for i in range(first, len(sizes) if at else 1):  # its first file is the one that names it
            if (i, at) in wrong or not 0 < sizes[i] <= total - at:
                continue
            if next(tries, None) is None:
                return None
            if same(i, at) and (rest := follow(i + 1, at + sizes[i])) is not None:
                return [(starts[i], sizes[i]), *rest]
            wrong.add((i, at))
        return None

    return follow(0, 0)
