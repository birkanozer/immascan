"""Run the shipped OCR (apps/api ocr.py) over a gen.py set and score its date hints (m30 spike).

    IMMASCAN_WEIGHTS_DIR=... uv run python tools/ocr_probe/measure.py SET
prints ms per print (2 ORT threads, master decode included), peak RSS, the hints that are right
(same day range as the label) and wrong, and lists every wrong one with its cause.
"""

import calendar
import json
import resource
import sys
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from immascan_api import ocr


def truth(t: dict[str, Any] | None) -> tuple[str, str] | None:
    if not t:
        return None
    y, m, d = t["y"], t.get("m", 1), t.get("d", 1)
    if t["kind"] == "year":
        return f"{y}-01-01", f"{y}-12-31"
    if t["kind"] == "month":
        return f"{y}-{m:02d}-01", f"{y}-{m:02d}-{calendar.monthrange(y, m)[1]}"
    return (f"{y}-{m:02d}-{d:02d}",) * 2


def main() -> None:
    cv2.setNumThreads(2)
    root = Path(sys.argv[1])
    labels = json.loads((root / "labels.json").read_text())
    times, right, wrong = [], 0, []
    for key, label in labels.items():
        t0 = time.perf_counter()
        lines = ocr.read(ocr.small_bgr(root / f"{key}.png"))
        times.append(time.perf_counter() - t0)
        if found := ocr.hint(lines):
            if truth(label["date"]) == (found[0]["from"], found[0]["to"]):
                right += 1
            else:
                wrong.append((key, label["lines"], label.get("inner"), found[1]))
    dated = sum(1 for v in labels.values() if v["date"])
    ms = np.array(times[1:]) * 1000
    print(
        f"{len(labels)} prints, {dated} dated: {right} right ({100 * right / dated:.1f} %), "
        f"{len(wrong)} wrong ({100 * len(wrong) / max(1, right + len(wrong)):.2f} % of hints)"
    )
    print(
        f"ms/print mean {ms.mean():.0f} median {np.median(ms):.0f} "
        f"p95 {np.percentile(ms, 95):.0f}; "
        f"peak RSS {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MB"
    )
    for key, border, inner, line in wrong:
        print("wrong", key, "border:", border, "picture:", inner, "read:", line)


if __name__ == "__main__":
    main()
