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
"""

import json
import math
import os
import resource
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

PASSES = 3  # warm passes, median; the cold call (model load) is reported apart
MIN_PASS_S = 1.0  # a pass loops until this long: a 10 ms CFS period then throttles even short calls
DPI = 300
PAGE = (2480, 3508)  # A4 at 300 dpi
BORDER_TEXT = ("12 06 1987", "'74 AUG")  # printed in each print's lower border, for the OCR
STEPS = ("page", "split", "orient:v1", "orient:v2", "render", "ocr")
ONNX = ("orient:v1", "orient:v2", "ocr")  # NEON vs AVX2: scaled by r_ml, not r
ONNX_THREADS = 2  # intra_op_num_threads of the app's ONNX sessions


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
    shots = sorted(orientation.BENCH.glob("*.jpg"))
    for k, (cy, angle, text) in enumerate(zip((900, 2500), (2.5, -3.0), BORDER_TEXT, strict=True)):
        shot = np.asarray(cv2.imread(str(shots[4 + k])), np.uint8)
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


def main() -> None:
    if sys.argv[1:2] == ["--sim"]:
        return sim(sys.argv[2], sys.argv[3:])
    if len(sys.argv) == 3:
        return child(sys.argv[1], Path(sys.argv[2]))
    return bench()


if __name__ == "__main__":
    main()
