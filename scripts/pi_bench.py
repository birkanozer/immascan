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
      [--review] [-e KEY=VALUE ...]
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
  Verdict, per-process peaks and jobs (time, most anon memory in the container while it ran) to
  stdout, raw JSON line to stderr.
"""

import argparse
import contextlib
import itertools
import json
import math
import os
import resource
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
from collections.abc import Callable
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
            names = {"resource_tracker": "resource-tracker", "forkserver": "forkserver",
                     "urllib": "healthcheck", "runc": "runc", "uvicorn": "api"}  # fmt: skip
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


def review(
    api: Any, ids: list[str], settle: Callable[[str], list[str]], watch: Watch, raw: dict[str, Any]
) -> list[str]:
    """The Review requests that decode a photo or load a model in the API process."""
    look = {"enabled": True, "preset": "faded"}

    def ask(when: str, photo: str) -> None:
        for method, what, body in (
            ("GET", "colour/presets", None),
            ("GET", "colour/auto", None),
            ("POST", "colour/lut", look),
            ("POST", "colour/preview", look | {"clahe": True}),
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

    for photo in ids:
        ask("idle", photo)
    for strength in (80, 60):  # two renders a photo, after and next to such requests
        for photo in ids:
            api.call("PATCH", f"/api/photos/{photo}", {"colour": look | {"strength": strength}})
        for photo in ids:
            ask("busy", photo)
        if failed := settle("review renders"):
            return failed
    api.call("PATCH", "/api/photos", {"ids": ids, "status": "ready"})
    config = {"path": "bench"}
    target = api.call("POST", "/api/targets", {"kind": "folder", "name": "b", "config": config})
    api.call("POST", "/api/exports", {"photo_ids": ids, "target_id": target["id"]})
    return settle("export")


def scenario(base: str, watch: Watch, page: bytes, raw: dict[str, Any]) -> list[str]:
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

    def settle(phase: str) -> list[str]:
        end, quiet = time.time() + PHASE_S, 0
        while time.time() < end:
            items = api.call("GET", "/api/jobs?limit=200")["items"]
            jobs.update({j["id"]: j for j in items})
            for j in items:
                # argon2's spike on top of the job's memory
                if j["status"] == "running" and j["id"] not in during:
                    during[j["id"]] = j["kind"]  # first: the spike may kill the API
                    api.call("POST", "/api/login", {"password": PASSWORD})
            busy = any(j["status"] in ("queued", "running") for j in items)
            quiet = 0 if busy else quiet + 1
            if quiet >= 6:
                return []
            time.sleep(0.25)
        return [f"{phase} jobs timed out"]

    if failed := settle("first-start"):
        return failed
    boundary = "immascan" + uuid.uuid4().hex
    head = f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="page.tif"\r\n'
    body = head.encode() + b"Content-Type: image/tiff\r\n\r\n" + page
    body += f"\r\n--{boundary}--\r\n".encode()
    for _ in range(raw["pages"]):
        api.call("POST", "/api/imports", raw=(f"multipart/form-data; boundary={boundary}", body))
    failed = settle("page")
    photos = api.call("GET", "/api/photos?limit=200")["items"]
    raw["photos"] = len(photos)
    raw["faces"] = sum(len(api.call("GET", f"/api/photos/{p['id']}/faces")) for p in photos)
    if raw["dust"] and photos and not failed:
        url = f"/api/photos/{photos[0]['id']}"
        api.call("PATCH", url, {"dust": {"enabled": True}})  # finds dust: the mask to edit
        failed = settle("dust mask")
        with api.opener.open(f"{base}{url}/dustmask", timeout=60) as res:
            size = struct.unpack(">2I", res.read(24)[16:])
        api.call("PUT", f"{url}/dustmask", raw=("image/png", thick_defect(*size)))
        failed = failed or settle("dust render")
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
    parser.add_argument("-e", action="append", default=[], metavar="KEY=VALUE")
    opts = parser.parse_args(argv)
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
    raw |= {"dust": opts.dust, "review": opts.review, "requests": {}, "low_memory": False}
    with tempfile.TemporaryDirectory() as tmp:  # the page: drawn by the image, it has the libraries
        cmd = ["docker", "run", "--rm", "--platform=linux/amd64", "-v", f"{scripts}:/b:ro"]
        cmd += ["-v", f"{scripts.parent / FACE_FIXTURE}:{FACE}:ro"]
        cmd += ["--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{tmp}:/w", opts.image]
        subprocess.run([*cmd, "python", "/b/pi_bench.py", "page", "/w"], check=True,
                       capture_output=True)  # fmt: skip
        page = (Path(tmp) / "page.tif").read_bytes()
    # /data is the image's VOLUME: an anonymous one, owned by its user, on disk (a tmpfs would
    # count against the cap); `rm -v` drops it
    cmd = ["docker", "run", "-d", "--platform=linux/amd64", "--name", name]
    cmd += ["-p", "127.0.0.1::8470", "--read-only", "--tmpfs", "/tmp", "--cap-drop=ALL"]
    cmd += ["--security-opt=no-new-privileges:true", "--cpuset-cpus=0-3"]
    cmd += [f"--memory={opts.mem}m", f"--memory-swap={opts.mem}m"]
    cmd += ["-e", "IMMASCAN_EXPORT_ROOT=/data"] if opts.review else []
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
            reasons = scenario(base, watch, page, raw)
        except (OSError, HTTPException, ValueError, subprocess.CalledProcessError) as e:
            reasons = [f"container or API lost: {type(e).__name__}"]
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
    if raw["photos"] != 2 * opts.pages:
        reasons.append(f"{raw['photos']} photos, not {2 * opts.pages}")
    if not raw["faces"]:
        reasons.append("no face found")
    raw["login_during"] = sorted(raw["login_during"].values())
    if not {"scan_split", "photo_render"} & set(raw["login_during"]):
        reasons.append("no login while a split or render ran")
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
