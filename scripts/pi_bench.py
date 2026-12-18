"""Synthetic Pi-class benchmark (m33): time and peak RSS of the heavy steps on a generated 300 dpi
page of two prints (the public-domain photos of `orientation_bench/`): split, orientation v1 and
v2 per photo, render, printed-date OCR per photo. Each step runs in its own process, so the peak
RSS is that step's alone (model load included); one JSON line goes to stdout. Capped x86 numbers
only: not Pi speed. Memory and order of magnitude are the use, never a conversion.

Usage (inside the core image, so its weights and libraries are there):
  docker run --rm --cpuset-cpus=0-3 --memory=8g --memory-swap=8g \\
    -v "$PWD/scripts:/b:ro" IMAGE python /b/pi_bench.py
  (then again with --memory=4g --memory-swap=4g; a step killed by the cap reports "killed")
"""

import json
import os
import resource
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPS = 3  # warm passes over both photos; the cold call (model load) is reported apart
DPI = 300
PAGE = (2480, 3508)  # A4 at 300 dpi
BORDER_TEXT = ("12 06 1987", "'74 AUG")  # printed in each print's lower border, for the OCR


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
    start = time.perf_counter()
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
    return {"s": round(time.perf_counter() - start, 2), "photos": len(rects)}


def _timed(call: Callable[[Any], object], items: list[Any]) -> dict[str, Any]:
    """Cold call on the first item (model load), then REPS warm passes over all of them."""
    start = time.perf_counter()
    call(items[0])
    cold = time.perf_counter() - start
    start = time.perf_counter()
    for _ in range(REPS):
        for item in items:
            call(item)
    warm = (time.perf_counter() - start) / (REPS * len(items))
    return {"cold_ms": round(1000 * cold), "ms_per_photo": round(1000 * warm)}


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

    ms = []
    for i, _ in enumerate(sorted(work.glob("master*.tif"))):
        photo = Photo(master_path=f"master{i}.tif", rotation=0, colour=None, dust=None)
        start = time.perf_counter()
        imaging.render(work, photo).write_to_file(str(work / f"render{i}.jpg"), Q=90)
        ms.append(round(1000 * (time.perf_counter() - start)))
    return {"ms_per_photo": ms}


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


def main() -> None:
    if len(sys.argv) == 3:
        return child(sys.argv[1], Path(sys.argv[2]))
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for step in ("page", "split", "orient:v1", "orient:v2", "render", "ocr"):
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
                "cgroup_peak_mb": peak and round(peak / 2**20),
                "oom_kills": cgroup("memory.events"),
                "steps": results,
            }
        )
    )


if __name__ == "__main__":
    main()
