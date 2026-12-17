"""Restoration probe (m25): are Strong colour cast and Dark distinct from Faded colour, and better
for their own prints? On the synthetic aged prints (apps/api/tests/aged.py, exact: ΔE to the
clean picture) and the licensed real scans of reports/20261214_0357_restore-presets (no reference:
the cast left in the near-neutral midtones, mean lightness, clipping).

    uv run python -I tools/restore_probe/distinct.py [manifest.csv]

prints Markdown tables. "diff" is the mean / max absolute difference from Faded colour's output, in
8-bit levels per channel (0 / 0: the same picture). Real scans are read from measure.IMAGES.
"""

import csv
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api" / "tests"))
sys.path.append(str(Path(__file__).resolve().parent))  # after tests/: its synthetic.py wins
from aged import AGINGS, SOURCES, delta_e, restore_as
from immascan_api import restore
from measure import IMAGES, load
from measure import measure as no_ref

PRESETS: tuple[restore.Preset, ...] = ("faded", "cast", "dark")


def diff(a: np.ndarray, b: np.ndarray) -> str:
    d = np.abs(np.round(a * 255) - np.round(b * 255))
    return f"{d.mean():.1f} / {d.max():.0f}"


def readable(path: Path) -> bool:  # a download refused (HTTP 429) leaves a page, not a picture
    try:
        load(path)
    except Exception:  # missing or not an image: left out, the count says so
        return False
    return True


def synthetic() -> None:
    print("| source | aged as | preset meant | ΔE aged | " + " | ".join(
        f"ΔE {p}" for p in PRESETS) + " | cast diff | dark diff |")  # fmt: skip
    print("|---" * (4 + len(PRESETS) + 2) + "|")
    for s, clean_of in SOURCES.items():
        clean = clean_of()
        for kind, a in AGINGS.items():
            if a.preset not in ("faded", "cast", "dark"):
                continue
            aged = np.clip(a.age(clean), 0, 1).astype(np.float32)
            want = a.want(clean)
            outs = {p: restore_as(aged, p, None) for p in PRESETS}
            de = " | ".join(f"{delta_e(outs[p], want):.2f}" for p in PRESETS)
            vs = f"{diff(outs['cast'], outs['faded'])} | {diff(outs['dark'], outs['faded'])}"
            print(f"| {s} | {kind} | {a.preset} | {delta_e(aged, want):.2f} | {de} | {vs} |")


def licensed(manifest: Path) -> None:
    rows = [e for e in csv.DictReader(manifest.open()) if readable(IMAGES / f"{e['id']}.jpg")]
    print(f"\n{len(rows)} licensed scans found in {IMAGES}\n")
    cols = "cast left | L mean | L sd | clip lo % | clip hi % | diff from faded"
    print(f"| type | n | preset | {cols} |")
    print("|---" * 9 + "|")
    for kind in dict.fromkeys(e["type"] for e in rows):
        group = [e for e in rows if e["type"] == kind]
        stats: dict[str, list[list[float]]] = {p: [] for p in ("original", *PRESETS)}
        diffs: dict[str, list[tuple[float, float]]] = {p: [] for p in PRESETS}
        for e in group:
            rgb = load(IMAGES / f"{e['id']}.jpg")
            box, _ = restore.inset(rgb)
            outs = {p: restore_as(rgb, p, None) for p in PRESETS}
            for name, out in (("original", rgb), *outs.items()):
                m = no_ref(out, box)
                stats[name].append([m["cast"], m["l_mean"], m["l_sd"], m["clip_lo_pct"],
                                    m["clip_hi_pct"]])  # fmt: skip
            for p in PRESETS:
                d = np.abs(np.round(outs[p] * 255) - np.round(outs["faded"] * 255))
                diffs[p].append((float(d.mean()), float(d.max())))
        for name, vals in stats.items():
            med = np.nanmedian(np.array(vals), axis=0)
            dd = diffs.get(name)
            dtxt = f"{np.mean([x for x, _ in dd]):.1f} / {max(y for _, y in dd):.0f}" if dd else ""
            print(f"| {kind} | {len(group)} | {name} | " + " | ".join(f"{v:.2f}" for v in med)
                  + f" | {dtxt} |")  # fmt: skip


if __name__ == "__main__":
    synthetic()
    root = Path(__file__).resolve().parents[2]
    licensed(Path(sys.argv[1]) if len(sys.argv) > 1 else
             root / "reports" / "20261214_0357_restore-presets" / "manifest.csv")  # fmt: skip
