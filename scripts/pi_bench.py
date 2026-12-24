"""Synthetic Pi-class benchmark (m33): time and peak RSS of the heavy steps on a generated 300 dpi
page of two prints (the public-domain photos of `orientation_bench/`): split, orientation v1 and
v2 per photo, render, printed-date OCR per photo. Each step runs in its own process, so the peak
RSS is that step's alone (model load included); one JSON line goes to stdout. A step's time is the
median of three passes, each looping it for at least a second (so a CPU quota bites).

Usage, one run (inside the core image, so its weights and libraries are there):
  docker run --rm --cpuset-cpus=0-3 --memory=8g --memory-swap=8g \\
    -v "$PWD/scripts:/b:ro" IMAGE python /b/pi_bench.py
  (a step killed by the memory cap reports "killed")
Pi simulation (on the host, needs docker; amd64 image, CPUs 0-3 distinct physical cores):
  python3 scripts/pi_bench.py --sim IMAGE [PROFILE ...]
  runs the image unthrottled (best of three), then per Pi profile: under its RAM (swap off) for
  memory and OOM, and under CFS quotas (10 ms period) for time. A quota of cores*r >= 1 does not
  slow one thread, so for split and render the all-core run (quota cores*r) is a lower bound and
  the one-core run (quota r) an upper bound. The ONNX steps run 2 threads, throttled at 2*r_ml: an
  upper bound too, as their threads spin-wait on the shared quota and YuNet runs 4 threads. The
  scaled range (x86 time / r) is the estimate; r is calibrated against published Pi results.
App scenario (on the host, needs docker with the systemd cgroup driver; the m34 pass criterion):
  python3 scripts/pi_bench.py --app IMAGE [--mem MB] [--pages N] [--auto-colour] [--dust]
      [--review] [--disc N [--title MB[:MINUTES]]] [-e KEY=VALUE ...]
  runs the real container as deploy/compose.yaml does, on an empty data volume, capped at MB
  (default: the Zero 2 W's, swap off): setup, first-start jobs, one page import (split, cut,
  renders), another login during each job it sees running. PASS (exit 0): no oom_kill,
  every job done, two photos a page. `--pages 9` is the soak (54 jobs, queued at once);
  `--auto-colour` turns on automatic colour correction, so a render also measures and corrects;
  `--dust` then approves a thick defect on one photo, so its render fills it (MI-GAN,
  or Telea in low-memory mode); `--review` does what a user does in Review: the colour requests and
  a drawn face box on every photo, first with nothing running, then while the renders this queues
  run (asking again on `app_busy`, as the web does), and an export. When the app says low-memory
  mode is on, its log must say that the zygote runs the jobs. One print of
  each page shows a face, so SFace runs too.
  `--disc N` takes a disc instead of a page (m36): N photos of 8 MP, a progressive one of 8 MP, one
  of 24 MP turned by its EXIF (the largest that low-memory mode takes), all with a face, and an
  interlaced PNG of 196 MP that must be refused as too large. It is read, accepted whole (import and
  analysis; with `--review` such requests and logins meanwhile) and exported. `--review` and
  `--dust` correct the two large ones. A stand-in for the Rust indexer lists the files
  (`apps/web/e2e/fake_indexer.py`), so carving is not measured. Every half second the web is asked
  for something small: each answer must come, within ANSWER_S.
  `--title MB` adds a DVD title of that size to the disc (m37), an hour long unless MINUTES says
  otherwise: two portraits that move, MPEG-2 and AC-3, made by Debian's ffmpeg (our own has no
  encoder) straight into the disc's image, in four files. It is looked through without a face
  search, then with one, and exported with the photos. Somebody logs in every 20 s, and an A4
  page comes in during each kind of long job: its split must start within SCAN_WAIT_S. Needs
  about eight times the title of free disk.
  Verdict, per-process peaks and jobs (time, most anon memory in the container while it ran) to
  stdout, raw JSON line to stderr.
"""

import argparse
import contextlib
import hashlib
import itertools
import json
import math
import os
import resource
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zlib
from collections.abc import Callable, Iterator
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from typing import Any, NamedTuple

PASSES = 3  # warm passes, median; the cold call (model load) is reported apart
MIN_PASS_S = 1.0  # a pass loops until this long: a 10 ms CFS period then throttles even short calls
DPI = 300
FACE = Path("/face.jpg")  # --app mounts it; the image has no picture of a face
PAGE = (2480, 3508)  # A4 at 300 dpi
FACE_FIXTURE = "apps/api/tests/fixtures/faces/armstrong.jpg"
BORDER_TEXT = ("12 06 1987", "'74 AUG")  # printed in each print's lower border, for the OCR
STEPS = ("page", "split", "orient:v1", "orient:v2", "render", "ocr")
ONNX = ("orient:v1", "orient:v2", "ocr")  # NEON vs AVX2: scaled by r_ml, not r
ONNX_THREADS = 2  # intra_op_num_threads of the app's ONNX sessions
ZYGOTE_LOG = "jobs run in children of a zygote"  # immascan_api/zygote.py
ANSWER_S = 15  # the longest the web may take for a small answer while jobs run
INDEXER = "apps/web/e2e/fake_indexer.py"
SECTOR = 2048
# the longest a page may wait for its split: a slice (20 s) and the step it ends (2 minutes of
# video, 26 s in this mode). An export has no slices: its wait is only shown (BACKLOG)
SCAN_WAIT_S = 50
CLIPS_IMAGE = "immascan-clips"  # Debian's ffmpeg, as scripts/make_video_clips.sh builds it
CLIPS_DOCKERFILE = b"""FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg xz-utils \\
    && rm -rf /var/lib/apt/lists/*
"""
# a minute with two faces, then the same over and over: the clock goes on
TITLE_CLIP = """set -e
ffmpeg -nostdin -v error -f lavfi -i color=0x808080:s=720x576:r=25:d=60 \
  -loop 1 -framerate 25 -i /faces/armstrong.jpg -loop 1 -framerate 25 -i /faces/twain.jpg \
  -f lavfi -i sine=300:r=48000:d=60 -filter_complex \
  "[1]crop=330:400:430:150,scale=-2:300[a];[2]crop=iw:900:0:60,scale=-2:300[b];
   [0][a]overlay=x=20+2*t:y=60+2*t[c];[c][b]overlay=x=420-2*t:y=200-2*t,
   noise=alls=9:allf=t,setsar=16/15" \
  -map 3:a -t 60 -c:v mpeg2video -b:v ${1}k -minrate ${1}k -maxrate ${1}k -bufsize 1835k \
  -g 12 -bf 2 -c:a ac3 -b:a 192k -ac 2 -f dvd /tmp/minute.vob
ffmpeg -nostdin -v error -stream_loop $(($2 - 1)) -i /tmp/minute.vob \\
  -map 0:v -map 0:a -c copy -f dvd -"""
PHASE_S = 600  # app scenario: health, first-start jobs, page jobs; each


class Profile(NamedTuple):
    cores: int
    mem_mb: int  # the board's RAM less what Pi OS Lite and docker take (swap off)
    r: tuple[float, float]  # per-core speed vs this host's core, 7-Zip 16.02 / Geekbench 6
    r_ml: tuple[float, float]  # the same for CNN inference (MobileNet class)


# speed of one Pi core relative to one i5-9300H core (CPUs 0-3). r: Geekbench 6 single (published,
# low; the A53 boards: Pi 4's GB6/7-Zip share applied) to p7zip 16.02 single (sbc-bench vs this
# host, high). r_ml: Pi 5 from peak FP32 FMA width x clock (low) to ncnn MobileNetV3 (high,
# inflated by fp16 on A76); the others from the Pi 5 by the published cross-Pi MobileNet ratios
# (ncnn, TFLite), checked against orientation v1 here. Sources: the pi-sim report.
PROFILES = {
    "zero2w": Profile(4, 320, (0.11, 0.23), (0.014, 0.057)),
    "pi3b+": Profile(4, 640, (0.12, 0.27), (0.026, 0.075)),
    "pi4b-2g": Profile(4, 1536, (0.22, 0.48), (0.048, 0.123)),
    "pi5-4g": Profile(4, 3584, (0.50, 0.84), (0.30, 0.75)),
}


def make_page(work: Path) -> dict[str, Any]:
    import cv2
    import numpy as np
    import pyvips
    from immascan_api import orientation

    page = np.full((PAGE[1], PAGE[0], 3), 255, np.uint8)  # a flatbed lid
    shots = sorted(orientation.BENCH.glob("*.jpg"))[4:6]
    if FACE.exists():  # none of those has a face, so nothing would embed one
        shots[1] = FACE
    for k, (cy, angle, text) in enumerate(zip((900, 2500), (2.5, -3.0), BORDER_TEXT, strict=True)):
        shot = np.asarray(cv2.imread(str(shots[k])), np.uint8)
        fit = min(1500 / shot.shape[1], 1000 / shot.shape[0])  # a print fits 1500 x 1000 px
        pic = np.asarray(cv2.resize(shot, None, fx=fit, fy=fit))
        h, w = pic.shape[:2]
        paper = np.full((h + 160, w + 120, 3), 240, np.uint8)  # white border, caption below
        paper[60 : 60 + h, 60 : 60 + w] = pic
        cv2.putText(paper, text, (80, h + 125), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (40, 40, 40), 3)
        cv2.rectangle(paper, (0, 0), (paper.shape[1] - 1, paper.shape[0] - 1), (200, 200, 200), 1)
        m = cv2.getRotationMatrix2D((paper.shape[1] / 2, paper.shape[0] / 2), -angle, 1)
        m[:, 2] += (PAGE[0] / 2 - paper.shape[1] / 2, cy - paper.shape[0] / 2)
        warped = cv2.warpAffine(paper, m, PAGE, borderValue=(255, 255, 255))
        mask = cv2.warpAffine(np.full(paper.shape[:2], 255, np.uint8), m, PAGE) > 0
        page[mask] = warped[mask]
    img = pyvips.Image.new_from_array(page[..., ::-1].copy())  # BGR -> RGB
    img.copy(xres=DPI / 25.4, yres=DPI / 25.4, interpretation="srgb").tiffsave(
        str(work / "page.tif"), compression="deflate"
    )
    return {}


def make_disc(work: Path, count: int) -> dict[str, Any]:
    """The disc of `--disc` as an image for the stand-in indexer."""
    import pyvips

    sys.path.insert(0, "/e2e")
    from fake_indexer import write_disc

    def shot(w: int, h: int, n: int, **options: Any) -> bytes:
        """The face with something around it, moved a little for each `n`, and some noise."""
        face = pyvips.Image.new_from_file(str(FACE)).colourspace("srgb")
        face = face.resize(0.7 * h / face.height)
        img = face.embed(w // 4 + 7 * n, h // 8 + n, w, h, extend="mirror")
        noise = pyvips.Image.gaussnoise(w, h, sigma=6, mean=0, seed=n)
        img = (img + noise).cast("uchar").copy(interpretation="srgb").copy()
        taken = f"2006:07:{n % 28 + 1:02} 12:{n % 60:02}:00"
        text = f"{taken} (x, ASCII, {len(taken) + 1} components, {len(taken) + 1} bytes)"
        img.set_type(pyvips.GValue.gstr_type, "exif-ifd2-DateTimeOriginal", text)
        if turn := options.pop("orientation", None):
            img.set_type(pyvips.GValue.gint_type, "orientation", turn)
        return bytes(img.jpegsave_buffer(Q=92, **options))

    def files() -> Iterator[tuple[str, bytes]]:
        for n in range(count):
            yield f"DCIM/IMG_{n:04}.JPG", shot(3264, 2448, n)
        yield "DCIM/PROG_8.JPG", shot(3264, 2448, count, interlace=True, subsample_mode="off")
        yield "DCIM/TURN_24.JPG", shot(6000, 4000, count + 1, orientation=6)
        bomb = pyvips.Image.black(14000, 14000, bands=3).copy(interpretation="srgb")
        yield "DCIM/BOMB.PNG", bytes(bomb.pngsave_buffer(interlace=True))

    write_disc(work / "disc.img", files(), first=100)
    return {}


def add_title(work: Path, mb: int, minutes: int) -> None:
    """Puts a DVD title behind the files of the disc of `make_disc`. Runs on the host."""
    if subprocess.run(["docker", "image", "inspect", CLIPS_IMAGE], capture_output=True).returncode:
        subprocess.run(
            ["docker", "build", "-q", "-t", CLIPS_IMAGE, "-"], input=CLIPS_DOCKERFILE, check=True
        )
    faces = Path(__file__).resolve().parents[1] / Path(FACE_FIXTURE).parent
    kbit = round(mb * 8192 / (minutes * 60) - 192) * 97 // 100  # what the packets take off
    cmd = ["docker", "run", "--rm", "--network=none", "-v", f"{faces}:/faces:ro", CLIPS_IMAGE]
    cmd += ["bash", "-c", TITLE_CLIP, "title", str(kbit), str(minutes)]
    with (work / "disc.img").open("r+b") as disc:
        toc = json.loads(disc.readline())
        first = disc.seek(0, os.SEEK_END) // SECTOR
        disc.flush()
        subprocess.run(cmd, stdout=disc, check=True)
        end = disc.seek(0, os.SEEK_END) // SECTOR
        part = -(-(end - first) // 4)
        for n, at in enumerate(range(first, end, part), 1):
            size = min(part, end - at) * SECTOR
            toc.append([f"VIDEO_TS/VTS_01_{n}.VOB", size, at])
        head = json.dumps(toc).encode() + b"\n"
        if len(head) > 100 * SECTOR:
            sys.exit("the list does not fit before the first file")
        disc.seek(0)
        disc.write(head)


def step_split(work: Path) -> dict[str, Any]:
    import pyvips
    from immascan_api import imaging, scans
    from immascan_api.split import PHOTO_PREVIEW_LONG_SIDE

    path = work / "page.tif"
    found: list[int] = []

    def split(_: object) -> None:
        scans.make_preview(path, "bench", DPI)
        rgb = pyvips.Image.new_from_file(str(scans.preview_path(path, "bench"))).numpy()
        page = imaging.open_image(path, access="random")
        scale = max(page.width, page.height) / max(rgb.shape[:2])
        rects = imaging.detect(rgb, imaging.page_dpi(page, DPI) / scale, page)
        for i, r in enumerate(rects):
            scaled = {k: v if k == "angle" else v * scale for k, v in r.items()}
            imaging.cut(page, scaled, work / f"master{i}.tif")
            thumb = pyvips.Image.thumbnail(str(work / f"master{i}.tif"), PHOTO_PREVIEW_LONG_SIDE)
            thumb.colourspace("srgb").jpegsave(str(work / f"preview{i}.jpg"), Q=90)
        found[:] = [len(rects)]

    return _timed(split, [None]) | {"photos": found[0]}


def _timed(call: Callable[[Any], object], items: list[Any]) -> dict[str, Any]:
    """Cold call on the first item (model load), then the median of PASSES warm passes, each
    looping over all items for at least MIN_PASS_S; ms per call."""
    start = time.perf_counter()
    call(items[0])
    cold = time.perf_counter() - start
    means = []
    for _ in range(PASSES):
        calls, start = 0, time.perf_counter()
        while (took := time.perf_counter() - start) < MIN_PASS_S:
            for item in items:
                call(item)
            calls += len(items)
        means.append(took / calls)
    return {"cold_ms": round(1000 * cold), "ms": round(1000 * sorted(means)[PASSES // 2])}


def step_orient(work: Path, model: str) -> dict[str, Any]:
    import numpy as np
    import pyvips
    from immascan_api import imaging

    if model == "v2" and not imaging.v2_ready():
        return {"missing": True}
    bgrs = [
        np.ascontiguousarray(pyvips.Image.new_from_file(str(p)).numpy()[..., ::-1])
        for p in sorted(work.glob("preview*.jpg"))
    ]
    return _timed(lambda bgr: imaging.orient(bgr, model=model), bgrs)


def step_render(work: Path) -> dict[str, Any]:
    from immascan_api import imaging
    from immascan_api.models import Photo

    def render(i: int) -> None:
        photo = Photo(master_path=f"master{i}.tif", rotation=0, colour=None, dust=None)
        imaging.render(work, photo).write_to_file(str(work / f"render{i}.jpg"), Q=90)

    return _timed(render, list(range(len(list(work.glob("master*.tif"))))))


def step_ocr(work: Path) -> dict[str, Any]:
    from immascan_api import ocr

    if not ocr.available():
        return {"missing": True}
    lines: list[int] = []

    def read(path: Path) -> None:
        lines.append(len(ocr.read(ocr.small_bgr(path), [])))

    out = _timed(read, sorted(work.glob("master*.tif")))
    return out | {"lines_found": lines[: len(list(work.glob("master*.tif")))]}


def child(step: str, work: Path) -> None:
    name, _, arg = step.partition(":")
    out = {
        "page": lambda: make_page(work),
        "disc": lambda: make_disc(work, int(arg)),
        "split": lambda: step_split(work),
        "orient": lambda: step_orient(work, arg),
        "render": lambda: step_render(work),
        "ocr": lambda: step_ocr(work),
    }[name]()
    out["peak_rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
    print(json.dumps(out))


def cgroup(name: str) -> int | None:
    try:
        text = Path("/sys/fs/cgroup", name).read_text()
    except OSError:
        return None
    return int(text.split("oom_kill ")[1].split()[0]) if name == "memory.events" else int(text)


def bench() -> None:
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for step in STEPS:
            run = subprocess.run(
                [sys.executable, __file__, step, tmp], capture_output=True, text=True
            )
            if run.returncode:  # -9: the memory cap's OOM kill
                results[step] = {"killed": run.returncode, "stderr": run.stderr[-300:]}
                break
            results[step] = json.loads(run.stdout.splitlines()[-1])
    peak = cgroup("memory.peak")
    print(
        json.dumps(
            {
                "cpus": len(os.sched_getaffinity(0)),
                "load": [round(x, 1) for x in os.getloadavg()],  # the host's: others slow a run
                "cgroup_peak_mb": peak and round(peak / 2**20),
                "oom_kills": cgroup("memory.events"),
                "steps": results,
            }
        )
    )


def docker(image: str, *limits: str) -> dict[str, Any]:
    scripts = Path(__file__).resolve().parent
    cmd = ["docker", "run", "--rm", "--platform=linux/amd64", *limits, "-v", f"{scripts}:/b:ro"]
    run = subprocess.run([*cmd, image, "python", "/b/pi_bench.py"], capture_output=True, text=True)
    if run.returncode:  # the whole container killed: OOM before a step could report
        return {"killed": run.returncode, "stderr": run.stderr[-300:], "steps": {}}
    out: dict[str, Any] = json.loads(run.stdout.splitlines()[-1])
    return out


def quota(cpus: float) -> list[str]:
    period = max(10000, math.ceil(1000 / cpus))  # the kernel's least quota is 1 ms
    return [f"--cpu-period={period}", f"--cpu-quota={round(cpus * period)}"]


def mid(r: tuple[float, float]) -> float:
    return math.sqrt(r[0] * r[1])  # a throttle takes one r: the range's geometric middle


def ms(run: dict[str, Any], step: str) -> str:
    got = run["steps"].get(step, {})
    return str(got.get("ms", "killed" if "killed" in got or run.get("killed") else "-"))


def sim(image: str, names: list[str]) -> None:
    """x86 once, then per profile: its RAM cap alone (memory, OOM), and without a cap three CPU
    throttles: all cores at cores*r and one core at r (split and render: a bracket, see the
    docstring), and ONNX_THREADS * r_ml (the ONNX steps: their sessions run that many threads).
    A markdown table to stdout, every raw result as a JSON line to stderr."""
    tries = [docker(image, "--cpuset-cpus=0-3") for _ in range(3)]
    print(json.dumps({"x86": tries}), file=sys.stderr)
    base: dict[str, Any] = {"steps": {}}  # per step the best of three: host load only slows
    for step in STEPS[1:]:
        times = [t["steps"][step]["ms"] for t in tries if "ms" in t["steps"].get(step, {})]
        base["steps"][step] = {"ms": min(times)} if times else {}
    print("| profile | step | x86 ms | throttled ms | scaled ms | peak MB at cap |")
    print("|---|---|---|---|---|---|")
    for name in names or list(PROFILES):
        p = PROFILES[name]
        cores = f"--cpuset-cpus=0-{p.cores - 1}"
        limits = {
            "mem": [cores, f"--memory={p.mem_mb}m", f"--memory-swap={p.mem_mb}m"],
            "all": [cores, *quota(p.cores * mid(p.r))],
            "one": ["--cpuset-cpus=0", *quota(mid(p.r))],
            "ml": [cores, *quota(min(p.cores, ONNX_THREADS) * mid(p.r_ml))],
        }
        runs = {}
        for kind, args in limits.items():
            runs[kind] = docker(image, *args)
            print(json.dumps({name: {kind: runs[kind], "limits": args}}), file=sys.stderr)
        for step in STEPS[1:]:
            x86 = base["steps"].get(step, {}).get("ms")
            lo, hi = p.r_ml if step in ONNX else p.r
            scaled = f"{x86 / hi:.0f}-{x86 / lo:.0f}" if x86 else "-"
            throttled = (
                ms(runs["ml"], step)
                if step in ONNX
                else f"{ms(runs['all'], step)}-{ms(runs['one'], step)}"
            )
            got = runs["mem"]["steps"].get(step, {})
            peak = got.get("peak_rss_mb", "killed" if "killed" in got else "-")
            print(f"| {name} | {step} | {x86} | {throttled} | {scaled} | {peak} |")
        mem = runs["mem"]
        oom = " OOM" if mem.get("killed") or mem.get("oom_kills") else ""
        print(f"| {name} | container | | | | {mem.get('cgroup_peak_mb')}{oom} |")


class Watch(threading.Thread):
    """Samples a container's cgroup from the host, so nothing is added inside it: per-process peak
    RSS (VmHWM), memory.current and the oom_kill count. The cgroup is gone once the container
    exits, so the last values are kept."""

    def __init__(self, cid: str) -> None:
        super().__init__(daemon=True)
        # shortcut: the systemd cgroup driver's path, extend for a cgroupfs-driver host
        self.cg = Path(f"/sys/fs/cgroup/system.slice/docker-{cid}.scope")
        self.done = threading.Event()
        self.oom_kills: int | None = None  # None: never read, so no verdict
        self.peak_mb = 0
        self.procs: dict[str, tuple[str, int]] = {}  # pid -> (name, peak RSS MB)
        self.anon: list[tuple[float, int]] = []  # (time.time(), MB): what cannot be reclaimed

    def run(self) -> None:
        for n in itertools.count():
            if self.done.wait(0.02):
                return
            with contextlib.suppress(OSError):
                first = (self.cg / "memory.stat").read_text().splitlines()[0]  # "anon N"
                self.anon.append((time.time(), int(first.split()[1]) >> 20))
            if n % 12 == 0:
                self.sample()

    def anon_peak(self, start: float, end: float) -> int | None:
        return max((mb for at, mb in self.anon if start <= at <= end), default=None)

    def sample(self) -> None:
        try:
            events = (self.cg / "memory.events").read_text()
            self.oom_kills = int(events.split("oom_kill ")[1].split()[0])
            peak = self.cg / "memory.peak"
            self.peak_mb = max(self.peak_mb, round(int(peak.read_text()) / 2**20))
            pids = (self.cg / "cgroup.procs").read_text().split()
        except OSError:
            return
        found: dict[str, tuple[str, str, int]] = {}
        for pid in pids:
            try:
                status = Path("/proc", pid, "status").read_text()
                args = Path("/proc", pid, "cmdline").read_bytes().replace(b"\0", b" ").decode()
                fields = dict(line.split(":", 1) for line in status.splitlines())
                rss = int(fields["VmHWM"].split()[0]) // 1024
            except OSError, KeyError:  # gone meanwhile, or exiting
                continue
            # in this order: the multiprocessing helpers' command lines name uvicorn too
            names = {"immascan_api.decode": "decoder", "exiftool": "exiftool",
                     "resource_tracker": "resource-tracker", "forkserver": "forkserver",
                     "bin/ffmpeg": "ffmpeg", "bin/ffprobe": "ffprobe",
                     "api/health": "healthcheck", "runc": "runc", "uvicorn": "api"}  # fmt: skip
            name = next((v for k, v in names.items() if k in args), args[:40])
            found[pid] = (name, fields["PPid"].strip(), rss)
        for pid, (name, parent, rss) in found.items():
            if parent in found and found[parent][0].split()[0] == name:
                name += " child"  # a pool worker (or a forked one) has its parent's cmdline
            self.procs[pid] = (name, max(rss, self.procs.get(pid, ("", 0))[1]))

    def peaks(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for name, rss in self.procs.values():
            out[name] = max(rss, out.get(name, 0))
        return out


def thick_defect(w: int, h: int) -> bytes:
    """A grey PNG mask with one 40 px square, thicker than `restore.LARGE`: one for MI-GAN."""
    inside = range(h // 2, h // 2 + 40)
    line = bytes(w // 2) + b"\xff" * 40 + bytes(w - w // 2 - 40)
    rows = b"".join(b"\0" + (line if y in inside else bytes(w)) for y in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + crc

    head = struct.pack(">2I5B", w, h, 8, 0, 0, 0, 0)
    parts = (chunk(b"IHDR", head), chunk(b"IDAT", zlib.compress(rows)), chunk(b"IEND", b""))
    return b"\x89PNG\r\n\x1a\n" + b"".join(parts)


LOOK = {"enabled": True, "preset": "faded"}


def ask_review(api: Any, when: str, photo: str, watch: Watch, raw: dict[str, Any]) -> None:
    """The Review requests that decode a photo or load a model in the API process."""
    for method, what, body in (
        ("GET", "colour/presets", None),
        ("GET", "colour/auto", None),
        ("POST", "colour/lut", LOOK),
        ("POST", "colour/preview", LOOK | {"clahe": True}),
        ("POST", "faces", {"box": {"x": 0.3, "y": 0.2, "w": 0.3, "h": 0.4}}),
    ):
        begun, data = time.time(), json.dumps(body).encode() if body else None
        headers = {"X-ImmaScan": "1", "Content-Type": "application/json"}
        url = f"{api.base}/api/photos/{photo}/{what}"
        req = urllib.request.Request(url, data, headers, method=method)
        while True:
            try:
                with api.opener.open(req, timeout=120) as res:  # colour tables are not JSON
                    res.read()
                break
            except urllib.error.HTTPError as e:
                if e.code != 503 or time.time() - begun > PHASE_S:
                    raise
                time.sleep(1)
        took, anon = round(time.time() - begun, 1), watch.anon_peak(begun, time.time())
        raw["requests"].setdefault(f"{when} {what}", []).append((took, anon))


def review(
    api: Any, ids: list[str], settle: Callable[[str], list[str]], watch: Watch, raw: dict[str, Any]
) -> list[str]:
    """What a user does in Review, then an export."""
    for photo in ids:
        ask_review(api, "idle", photo, watch, raw)
    for strength in (80, 60):  # two renders a photo, after and next to such requests
        for photo in ids:
            api.call("PATCH", f"/api/photos/{photo}", {"colour": LOOK | {"strength": strength}})
        for photo in ids:
            ask_review(api, "busy", photo, watch, raw)
        if failed := settle("review renders"):
            return failed
    api.call("PATCH", "/api/photos", {"ids": ids, "status": "ready"})
    return send(api, ids, settle)


def fill_defect(base: str, api: Any, photo: str, settle: Callable[[str], list[str]]) -> list[str]:
    """Finds dust, then approves a thick defect."""
    url = f"/api/photos/{photo}"
    api.call("PATCH", url, {"dust": {"enabled": True}})
    failed = settle("dust mask")
    with api.opener.open(f"{base}{url}/dustmask", timeout=60) as res:
        size = struct.unpack(">2I", res.read(24)[16:])
    api.call("PUT", f"{url}/dustmask", raw=("image/png", thick_defect(*size)))
    return failed or settle("dust render")


def send(api: Any, ids: list[str], settle: Callable[[str], list[str]]) -> list[str]:
    config = {"path": "bench"}
    target = api.call("POST", "/api/targets", {"kind": "folder", "name": "b", "config": config})
    api.call("POST", "/api/exports", {"photo_ids": ids, "target_id": target["id"]})
    return settle("export")


class Probe(threading.Thread):
    """Asks the web for the running jobs every half second: how long the answers take, how many
    fail, and for how long each kind of job was seen running."""

    def __init__(self, api: Any) -> None:
        super().__init__(daemon=True)
        self.api, self.done = api, threading.Event()
        self.slowest, self.asked, self.lost = 0.0, 0, 0
        self.busy: dict[str, float] = {}

    def run(self) -> None:
        last = time.time()
        while not self.done.wait(0.5):
            begun = time.time()
            self.asked += 1
            try:
                items = self.api.call("GET", "/api/jobs?status=running&limit=20")["items"]
            except OSError, HTTPException:
                self.lost, items = self.lost + 1, []
            now = time.time()
            self.slowest = max(self.slowest, now - begun)
            for kind in {j["kind"] for j in items}:
                self.busy[kind] = self.busy.get(kind, 0.0) + now - last
            last = now


class Pages(threading.Thread):
    """Somebody scans while a long job runs: a page comes in once for each phase and kind of job."""

    def __init__(self, api: Any, page: bytes, raw: dict[str, Any]) -> None:
        super().__init__(daemon=True)
        self.api, self.page, self.raw, self.done = api, page, raw, threading.Event()
        self.phase, self.sent = "", list[str]()

    def run(self) -> None:
        while not self.done.wait(1):
            with contextlib.suppress(OSError, HTTPException):
                items = self.api.call("GET", "/api/jobs?status=running&limit=20")["items"]
                for j in items:
                    what = f"{self.phase}, {j['kind']}"
                    long = j["kind"] in ("video_scan", "export") or j["payload"].get("last")
                    if long and what not in self.sent and self.phase:
                        time.sleep(2)  # well inside a step
                        send_page(self.api, self.page)
                        self.sent.append(what)
                        break

    def waits(self) -> dict[str, float]:
        """How long the split of each page waited, by what ran when it came."""
        jobs = [j for _, j in sorted(self.raw["jobs"].items())]
        came = [j for j in jobs if j["kind"] == "import"]
        began = {
            j["payload"]["scan_id"]: j["started_at"] for j in jobs if j["kind"] == "scan_split"
        }
        out = {}
        for what, j in zip(self.sent, came, strict=True):
            split = datetime.fromisoformat(began[j["payload"]["scan_id"]])
            wait = split - datetime.fromisoformat(j["created_at"])
            out[what] = round(wait.total_seconds(), 1)
        return out


def send_page(api: Any, page: bytes) -> None:
    boundary = "immascan" + uuid.uuid4().hex
    head = f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="page.tif"\r\n'
    body = head.encode() + b"Content-Type: image/tiff\r\n\r\n" + page
    body += f"\r\n--{boundary}--\r\n".encode()
    api.call("POST", "/api/imports", raw=(f"multipart/form-data; boundary={boundary}", body))


def read_disc(api: Any, image: Path, login: Callable[[], None]) -> str:
    """Plays the disc reader program for one disc; the id of the read disc."""
    from smoke import Api

    count = image.stat().st_size // SECTOR
    agent = Api(api.base)
    code = api.call("POST", "/api/agents/code")["code"]
    paired = {"code": code, "host": "bench", "version": "0.0.0", "protocol": 1}
    key = agent.call("POST", "/api/agent/pair", paired)["key"]
    agent.opener.addheaders = [("Authorization", f"Bearer {key}")]
    drive = {"id": "sr0", "model": "BENCH", "state": "ready", "disc_id": None, "pass": None,
             "lba": None, "bytes_per_s": None, "error": None}  # fmt: skip

    def poll() -> list[dict[str, Any]]:
        body = {"protocol": 1, "version": "0.0.0", "drives": [drive]}
        return list(agent.call("POST", "/api/agent/poll", body)["want"])

    poll()
    info = {"media": "dvd", "sector_bytes": SECTOR, "sectors": count, "label": "BENCH",
            "sessions": [{"first_lba": 0}], "encrypted": False,
            "tracks": [{"n": 1, "lba": 0, "sectors": count, "kind": "data"}],
            "volume_sha256": hashlib.sha256(image.name.encode()).hexdigest()}  # fmt: skip
    disc = agent.call("POST", "/api/agent/discs", {"drive": "sr0", "info": info})["disc_id"]
    drive["disc_id"] = disc
    poll()
    me = next(a["id"] for a in api.call("GET", "/api/agents")["items"] if a["name"] == "bench")
    api.call("POST", f"/api/discs/{disc}/read", {"agent_id": me, "drive": "sr0"})
    while not (want := poll()):
        time.sleep(0.2)
    with image.open("rb") as f:
        for at in range(0, count, 512):
            body = f.read(512 * SECTOR)
            headers = {"X-ImmaScan": "1", "Content-Type": "application/octet-stream",
                       "X-Sha256": hashlib.sha256(body).hexdigest()}  # fmt: skip
            url = f"{api.base}/api/agent/discs/{disc}/sectors/{at}"
            req = urllib.request.Request(url, body, headers, method="PUT")
            with agent.opener.open(req, timeout=60):
                pass
            if at % 8192 == 0:
                poll()
            if at % (1 << 18) == 0:  # 512 MB
                login()
    end = {"run": want[0]["run"], "outcome": "done"}
    agent.call("POST", f"/api/agent/discs/{disc}/finish", end)
    return str(disc)


def disc_scenario(
    base: str,
    api: Any,
    image: Path,
    settle: Callable[[str], list[str]],
    watch: Watch,
    raw: dict[str, Any],
    login: Callable[[], None],
) -> list[str]:
    """Read, accept, export the disc of `make_disc`."""
    probe = Probe(api)
    probe.start()
    page = image.with_name("page.tif")
    pages = Pages(api, page.read_bytes(), raw) if raw["title"] else None
    if pages:
        pages.start()
    phases: dict[str, Any] = raw["phases"]

    def timed(name: str, run: Callable[[], list[str]]) -> list[str]:
        begun = time.time()
        if pages:
            pages.phase = name
        failed = run()
        phases[name] = (round(time.time() - begun, 1), watch.anon_peak(begun, time.time()))
        return failed

    def import_all() -> list[str]:
        api.call("POST", f"/api/discs/{disc}/photos", {"accept": True, "new_album": "BENCH"})
        stop = threading.Event()

        def user() -> None:  # opens photos while the rest still comes in
            seen: set[str] = set()
            while not stop.wait(1):
                items = api.call("GET", "/api/photos?limit=500")["items"]
                if fresh := [p["id"] for p in items if p["id"] not in seen][:1]:
                    seen.update(fresh)
                    ask_review(api, "importing", fresh[0], watch, raw)

        busy = threading.Thread(target=user, daemon=True)
        if raw["review"]:
            busy.start()
        try:
            return settle("import and analysis")
        finally:
            stop.set()
            if raw["review"]:
                busy.join(PHASE_S)

    try:
        begun = time.time()
        disc = read_disc(api, image, login)
        phases["read"] = (round(time.time() - begun, 1), watch.anon_peak(begun, time.time()))
        failed = timed("list and check", lambda: settle("check")) or timed("import", import_all)
        out = api.call("GET", f"/api/discs/{disc}/photos")
        raw["import"] = out["import"]
        files = api.call("GET", f"/api/discs/{disc}/files?limit=500")["items"]
        raw["refused"] = {f["path"]: f["import_error"] for f in files if f["import_error"]}
        if raw["refused"] != {"DCIM/BOMB.PNG": "too_large"}:
            failed = [*failed, f"refused: {raw['refused']}"]
        if raw["title"] and not failed:
            failed = timed("faces in the video", lambda: look_for_faces(api, settle, raw))
        photos: list[dict[str, Any]] = []
        for status in ("ready", "review"):
            photos += api.call("GET", f"/api/photos?limit=500&status={status}")["items"]
        photos = [p for p in photos if p["original"]]  # not those of the pages
        ids = [p["id"] for p in photos]
        photos = [p for p in photos if p["media"] == "photo"]
        raw["photos"] = raw["import"]["added"]
        raw["faces"] = sum(len(api.call("GET", f"/api/photos/{i}/faces")) for i in ids)
        # the two large ones become corrected ones
        big = [p["id"] for p in photos if "IMG_" not in p["original"]["name"]]
        if raw["review"] and not failed:
            failed = timed("review", lambda: review(api, big, settle, watch, raw))
            ids = [i for i in ids if i not in big]
        if raw["dust"] and not failed:
            failed = timed(
                "dust", lambda: [f for i in big for f in fill_defect(base, api, i, settle)]
            )
        failed = failed or timed("export", lambda: send(api, ids, settle))
        sent = api.call("GET", "/api/exports?limit=200")["items"]
        raw["exports"] = sorted({f"{e['status']} {e['error'] or ''}".strip() for e in sent})
        if not failed and (len(sent) < len(ids) or raw["exports"] != ["done"]):
            failed = [f"{len(sent)} of {len(ids)} exports: {raw['exports']}"]
    finally:
        for thread in (probe, pages):
            if thread:
                thread.done.set()
                thread.join()
    if pages:
        raw["page_waits_s"] = waits = pages.waits()
        sliced = [s for what, s in waits.items() if not what.endswith(", export")]
        if not sliced or max(sliced) > SCAN_WAIT_S:
            failed = [*failed, "a page waited too long"]
    raw["web"] = {"asked": probe.asked, "lost": probe.lost, "slowest_s": round(probe.slowest, 1)}
    raw["busy_s"] = {k: round(v, 1) for k, v in probe.busy.items()}
    if probe.lost or probe.slowest > ANSWER_S:
        failed = [*failed, "the web did not answer"]
    return failed


def look_for_faces(api: Any, settle: Callable[[str], list[str]], raw: dict[str, Any]) -> list[str]:
    """The video was looked through without (the default in low-memory mode); now with."""
    [video] = [
        p for p in api.call("GET", "/api/photos?limit=500")["items"] if p["media"] == "video"
    ]
    url, found = f"/api/photos/{video['id']}", {}
    for faces in (False, True):
        if faces:
            api.call("POST", f"{url}/video/scan", {"faces": True})
            if failed := settle("faces in the video"):
                return failed
        v = api.call("GET", url)["video"]
        people = len(api.call("GET", f"{url}/faces"))
        found[f"faces {'on' if faces else 'off'}"] = (v["scan"], v["duration_ms"], people)
        if (v["scan"], v["faces"], bool(people)) != ("done", faces, faces):
            return [f"video: {v}, {people} people"]
    raw["video"] = found
    return []


def scenario(base: str, watch: Watch, made: Path, raw: dict[str, Any]) -> list[str]:
    """The user's flow against the running container; fills `raw`, returns why it fails."""
    from smoke import PASSWORD, Api

    api = Api(base)
    end = time.time() + PHASE_S
    while True:
        try:
            api.call("GET", "/api/health")
            break
        except OSError, HTTPException:
            if not watch.cg.exists() or time.time() > end:
                return ["no health"]
            time.sleep(0.5)
    api.call("POST", "/api/setup", {"password": PASSWORD})
    api.call("POST", "/api/login", {"password": PASSWORD})
    if raw["auto_colour"]:
        api.call("PUT", "/api/settings/auto_colour", {"enabled": True})
    low = api.call("GET", "/api/platform").get("low_memory")  # none before m34
    raw["low_memory"] = bool(low and low["on"])
    jobs: dict[str, Any] = raw["jobs"]
    during: dict[str, str] = raw["login_during"]

    def login() -> None:
        begun = time.time()
        api.call("POST", "/api/login", {"password": PASSWORD})
        raw["slowest_login_s"] = max(raw["slowest_login_s"], round(time.time() - begun, 1))

    asked: dict[str, float] = {}  # job -> the last login while it ran
    again = math.inf if raw["disc"] is None else 20  # the jobs of a disc run for minutes

    def settle(phase: str) -> list[str]:
        end, quiet = time.time() + PHASE_S + 20 * (raw["disc"] or 0), 0
        end += 2 * raw["title"]  # MB
        while time.time() < end:
            items = api.call("GET", "/api/jobs?limit=200")["items"]
            jobs.update({j["id"]: j for j in items})
            for j in items:
                # argon2's spike on top of the job's memory
                due = j["id"] not in asked or time.time() > asked[j["id"]] + again
                if j["status"] == "running" and due:
                    during[j["id"]] = j["kind"]  # first: the spike may kill the API
                    asked[j["id"]] = time.time()
                    login()
            busy = any(j["status"] in ("queued", "running") for j in items)
            quiet = 0 if busy else quiet + 1
            if quiet >= 6:
                return []
            time.sleep(0.25)
        return [f"{phase} jobs timed out"]

    if failed := settle("first-start"):
        return failed
    if raw["disc"] is not None:
        return disc_scenario(base, api, made, settle, watch, raw, login)
    for _ in range(raw["pages"]):
        send_page(api, made.read_bytes())
    failed = settle("page")
    photos = api.call("GET", "/api/photos?limit=200")["items"]
    raw["photos"] = len(photos)
    raw["faces"] = sum(len(api.call("GET", f"/api/photos/{p['id']}/faces")) for p in photos)
    if raw["dust"] and photos and not failed:
        failed = fill_defect(base, api, photos[0]["id"], settle)
    if raw["review"] and photos and not failed:
        failed = review(api, [p["id"] for p in photos], settle, watch, raw)
    return failed


def seconds(job: dict[str, Any]) -> float | None:
    if not (job["started_at"] and job["finished_at"]):
        return None
    start, end = (datetime.fromisoformat(job[k]) for k in ("started_at", "finished_at"))
    return round((end - start).total_seconds(), 1)


def anon_mb(job: dict[str, Any], watch: Watch) -> int | None:
    if not job["started_at"]:
        return None
    end = datetime.fromisoformat(job["finished_at"]).timestamp() if job["finished_at"] else math.inf
    return watch.anon_peak(datetime.fromisoformat(job["started_at"]).timestamp(), end)


def app(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="pi_bench.py --app")
    parser.add_argument("image")
    parser.add_argument("--mem", type=int, default=PROFILES["zero2w"].mem_mb, help="cap, MB")
    parser.add_argument("--pages", type=int, default=1)
    parser.add_argument("--auto-colour", action="store_true")
    parser.add_argument("--dust", action="store_true")
    parser.add_argument("--review", action="store_true")
    parser.add_argument("--disc", type=int, metavar="N", help="a disc of N photos, not a page")
    parser.add_argument("--title", default="0", metavar="MB[:MINUTES]", help="with a DVD title")
    parser.add_argument("-e", action="append", default=[], metavar="KEY=VALUE")
    opts = parser.parse_args(argv)
    title, minutes = (int(n) for n in f"{opts.title}:60".split(":")[:2])
    if title and opts.disc is None:
        parser.error("--title needs --disc")
    scripts = Path(__file__).resolve().parent
    name = f"immascan-pi-{uuid.uuid4().hex[:8]}"
    raw: dict[str, Any] = {"image": opts.image, "mem_mb": opts.mem, "env": opts.e, "jobs": {}}
    raw |= {
        "login_during": {},
        "photos": 0,
        "faces": 0,
        "pages": opts.pages,
        "auto_colour": opts.auto_colour,
    }
    raw |= {"title": title, "slowest_login_s": 0.0}
    raw |= {"disc": opts.disc, "phases": {}, "import": None}
    raw |= {"dust": opts.dust, "review": opts.review, "requests": {}, "low_memory": False}
    tmp = (
        tempfile.TemporaryDirectory()
    )  # the page or disc: drawn by the image, it has the libraries
    root = subprocess.run(["docker", "info", "-f", "{{.DockerRootDir}}"], check=True,
                          capture_output=True, text=True).stdout.strip()  # fmt: skip
    if title and min(shutil.disk_usage(d).free for d in (root, tmp.name)) < 8 * title << 20:
        sys.exit("too little free disk")
    indexer = ["-v", f"{scripts.parent / INDEXER}:/e2e/fake_indexer.py:ro"]
    cmd = ["docker", "run", "--rm", "--platform=linux/amd64", "-v", f"{scripts}:/b:ro", *indexer]
    cmd += ["-v", f"{scripts.parent / FACE_FIXTURE}:{FACE}:ro"]
    cmd += ["--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{tmp.name}:/w", opts.image]
    step, made = ("page", "page.tif") if opts.disc is None else (f"disc:{opts.disc}", "disc.img")
    for part in (step, "page") if title else (step,):
        drawn = subprocess.run([*cmd, "python", "/b/pi_bench.py", part, "/w"], capture_output=True)
        if drawn.returncode:
            sys.exit(drawn.stderr.decode()[-2000:])
    if title:
        add_title(Path(tmp.name), title, minutes)
    # /data is the image's VOLUME: an anonymous one, owned by its user, on disk (a tmpfs would
    # count against the cap); `rm -v` drops it
    cmd = ["docker", "run", "-d", "--platform=linux/amd64", "--name", name]
    cmd += ["-p", "127.0.0.1::8470", "--read-only", "--tmpfs", "/tmp", "--cap-drop=ALL"]
    cmd += ["--security-opt=no-new-privileges:true", "--cpuset-cpus=0-3"]
    cmd += [f"--memory={opts.mem}m", f"--memory-swap={opts.mem}m"]
    cmd += ["-e", "IMMASCAN_EXPORT_ROOT=/data"] if opts.review or opts.disc is not None else []
    if opts.disc is not None:
        cmd += [*indexer, "-e", "IMMASCAN_RIPPER_BIN=/e2e/fake_indexer.py"]
    cmd += [arg for pair in opts.e for arg in ("-e", pair)]
    watch = None
    try:
        cid = subprocess.run([*cmd, opts.image], check=True, capture_output=True, text=True)
        watch = Watch(cid.stdout.strip())
        watch.start()
        try:
            port = subprocess.run(["docker", "port", name, "8470"], check=True,
                                  capture_output=True, text=True)  # fmt: skip
            base = f"http://127.0.0.1:{port.stdout.split(':')[-1].strip()}"
            reasons = scenario(base, watch, Path(tmp.name) / made, raw)
        except (OSError, HTTPException, ValueError, subprocess.CalledProcessError) as e:
            reasons = [f"container or API lost: {type(e).__name__}"]
            if isinstance(e, urllib.error.HTTPError):
                reasons.append(f"{e.code} for {e.url}: {e.read(300)!r}")
        watch.done.set()
        watch.join()
        watch.sample()
        state = subprocess.run(["docker", "inspect", "-f", "{{.State.OOMKilled}}", name],
                               capture_output=True, text=True)  # fmt: skip
        killed = state.stdout.strip() == "true"
        logs = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
        if raw["low_memory"] and ZYGOTE_LOG not in logs.stderr + logs.stdout:
            reasons.append("low-memory mode without its job zygote")
    finally:
        if watch:
            watch.done.set()
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)
        tmp.cleanup()
    jobs = [
        {"kind": j["kind"], "status": j["status"], "error": j["error"], "s": seconds(j)}
        | {"anon_mb": anon_mb(j, watch)}
        for _, j in sorted(raw["jobs"].items())  # UUIDv7: creation order
    ]
    if watch.oom_kills is None:
        reasons.append("cgroup not readable")
    elif watch.oom_kills or killed:
        reasons.append("OOM")
    if any(j["status"] != "done" for j in jobs):
        reasons.append("job not done")
    want = 2 * opts.pages if opts.disc is None else opts.disc + 2
    if raw["photos"] != want:
        reasons.append(f"{raw['photos']} photos, not {want}")
    if not raw["faces"]:
        reasons.append("no face found")
    raw["login_during"] = sorted(raw["login_during"].values())
    heavy = (
        ("scan_split", "photo_render") if opts.disc is None else ("disc_import", "photo_analyse")
    )
    if not set(heavy) & set(raw["login_during"]):
        reasons.append(f"no login while {' or '.join(heavy)} ran")
    raw |= {"verdict": "FAIL" if reasons else "PASS", "reasons": reasons, "jobs": jobs}
    raw |= {"oom_kills": watch.oom_kills, "oom_killed": killed, "cgroup_peak_mb": watch.peak_mb}
    raw |= {"peak_rss_mb": watch.peaks(), "anon_peak_mb": watch.anon_peak(0, math.inf)}
    print(
        f"{raw['verdict']} {opts.image} at {opts.mem} MB: oom_kill={watch.oom_kills} "
        f"cgroup_peak={watch.peak_mb} MB anon_peak={raw['anon_peak_mb']} MB "
        f"logins_during={len(raw['login_during'])} photos={raw['photos']} faces={raw['faces']}"
        + (f" ({'; '.join(reasons)})" if reasons else "")
    )
    print("peak RSS MB:", ", ".join(f"{k} {v}" for k, v in raw["peak_rss_mb"].items()))
    if opts.disc is not None:
        print("Disc phases, (s, anon MB):", raw["phases"])
        print("Seconds a kind of job ran:", raw.get("busy_s"), "web:", raw.get("web"))
        print("Import:", raw["import"], "refused:", raw.get("refused"))
    if title:
        print("Pages waited, s:", raw.get("page_waits_s"), "slowest login:", raw["slowest_login_s"])
        print("Video (state, ms, people):", raw.get("video"), "exports:", raw.get("exports"))
    if opts.review:
        print("Review requests, (s, anon MB):")
        for name, calls in raw["requests"].items():
            print(f"  {name}:", *calls)
    for j in jobs:
        print(f"  {j['kind']} {j['status']} {j['s']} s, anon {j['anon_mb']} MB", j["error"] or "")
    print(json.dumps(raw), file=sys.stderr)
    sys.exit(1 if reasons else 0)


def main() -> None:
    if sys.argv[1:2] == ["--app"]:
        return app(sys.argv[2:])
    if sys.argv[1:2] == ["--sim"]:
        return sim(sys.argv[2], sys.argv[3:])
    if len(sys.argv) == 3:
        return child(sys.argv[1], Path(sys.argv[2]))
    return bench()


if __name__ == "__main__":
    main()
