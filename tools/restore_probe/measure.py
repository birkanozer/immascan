"""Restoration probe (m20): no-reference numbers and contact sheets for real scans of old prints.

The images stay outside git (real people): IMAGES/<id>.jpg, listed in the committed manifest
(id, type, licence, source). There is no ground truth for a real print, so the numbers describe
the picture inside its paper border before and after each variant: the cast of the near-neutral
midtones (LAB a*/b*), clipping, lightness range and contrast, colourfulness and the tone's hue.

    uv run python -I tools/restore_probe/measure.py reports/<STAMP>_restore-presets/manifest.csv
        [sheets dir]

writes numbers.csv next to the manifest, prints the per-type medians as a Markdown table and
saves one contact sheet per type (rows: prints, columns: variants) to SHEETS or the given dir.
Variants: the original, today's correction forced on, and automatic correction (the picked
preset applied, column `pick`).
"""

import csv
import sys
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np
import pyvips
from immascan_api import restore
from numpy.typing import NDArray

ROOT = Path("/data/immascan-probe/restore-set")
IMAGES, SHEETS = ROOT / "images", ROOT / "sheets"
SIDE = 1000  # long side of the measured copy (the app measures a ~1 Mpx copy too)
TILE = 300  # contact sheet tile height, px
Rgb = NDArray[np.float32]


def load(path: Path) -> Rgb:
    return np.asarray(restore.to_unit(pyvips.Image.thumbnail(str(path), SIDE)).numpy(), np.float32)


def faded_colour(rgb: Rgb) -> Rgb:
    """Today's colour restoration forced on (strength 100, no CLAHE)."""
    img = pyvips.Image.new_from_array(rgb)
    out = restore.global_colour(img, restore.ColourIn(), restore.colour_params(rgb))
    return np.asarray(out.numpy() / 255, np.float32)


def auto(rgb: Rgb) -> Rgb:
    """What automatic correction does (m20): the picked preset applied, or nothing."""
    c = restore.ColourOut.model_validate(restore.auto_colour(rgb))
    if not c.enabled:
        return rgb
    params = restore.colour_params(rgb, None, c.preset, c.keep_tone)
    out = restore.global_colour(pyvips.Image.new_from_array(rgb), c, params)
    return np.asarray(out.numpy() / 255, np.float32)


VARIANTS: dict[str, Callable[[Rgb], Rgb]] = {
    "original": lambda rgb: rgb,
    "faded_colour": faded_colour,
    "auto": auto,
}


def measure(rgb: Rgb, box: restore.Box) -> dict[str, float]:
    top, bottom, left, right = box
    h, w = rgb.shape[:2]
    px = rgb[top : h - bottom, left : w - right].reshape(-1, 3)
    lab = restore._lab(px)
    grey = restore._neutral_mask(lab)
    cast_a, cast_b = np.median(lab[grey, 1:], axis=0) if grey.any() else (np.nan, np.nan)
    light, chroma = lab[:, 0], np.hypot(lab[:, 1], lab[:, 2])
    l_lo, l_hi = np.percentile(light, [1, 99])
    mean_a, mean_b = lab[:, 1].mean(), lab[:, 2].mean()
    # hue spread: 1 - mean resultant length of the hues of the colourful pixels (0 = one hue)
    hue = np.arctan2(lab[chroma > 10, 2], lab[chroma > 10, 1])
    spread = 1 - np.hypot(np.cos(hue).mean(), np.sin(hue).mean()) if hue.size > 100 else np.nan
    return {
        "cast": float(np.hypot(cast_a, cast_b)),
        "cast_a": float(cast_a),
        "cast_b": float(cast_b),
        "clip_lo_pct": float(100 * (px <= 0.5 / 255).any(1).mean()),
        "clip_hi_pct": float(100 * (px >= 254.5 / 255).any(1).mean()),
        "l_p1": float(l_lo),
        "l_p99": float(l_hi),
        "l_range": float(l_hi - l_lo),
        "l_mean": float(light.mean()),
        "l_sd": float(light.std()),
        "chroma": float(chroma.mean()),
        "tone_hue": float(np.degrees(np.arctan2(mean_b, mean_a)) % 360),
        "tone_chroma": float(np.hypot(mean_a, mean_b)),
        "hue_spread": float(spread),
    }


def tile(rgb: Rgb, label: str) -> NDArray[np.uint8]:
    h, w = rgb.shape[:2]
    small = cv2.resize(rgb, (round(w * TILE / h), TILE), interpolation=cv2.INTER_AREA)
    right = max(6, 180 - small.shape[1])  # room for the label under a narrow portrait
    out = cv2.copyMakeBorder((small * 255 + 0.5).astype(np.uint8), 0, 40, 0, right,
                             cv2.BORDER_CONSTANT, value=(255,) * 3)  # fmt: skip
    for k, text in enumerate(label.split("\n")):
        cv2.putText(out, text, (4, TILE + 16 + 17 * k), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0,) * 3)
    return np.asarray(out, np.uint8)


def sheet(rows: list[list[NDArray[np.uint8]]]) -> NDArray[np.uint8]:
    lines = [np.hstack(r) for r in rows]
    width = max(line.shape[1] for line in lines)
    pads = [((0, 0), (0, width - line.shape[1]), (0, 0)) for line in lines]
    return np.vstack([np.pad(x, p, constant_values=255) for x, p in zip(lines, pads, strict=True)])


def main(manifest: Path, sheets_dir: Path = SHEETS) -> None:
    entries = list(csv.DictReader(manifest.open()))
    records: list[dict[str, object]] = []
    sheets: dict[str, list[list[NDArray[np.uint8]]]] = {}
    for e in entries:
        rgb = load(IMAGES / f"{e['id']}.jpg")
        box, _ = restore.inset(rgb)
        params = restore.colour_params(rgb)
        pick = restore.pick_preset(rgb).preset or "none"
        row = []
        for name, variant in VARIANTS.items():
            out = variant(rgb)
            m = measure(out, box)
            records.append({"id": e["id"], "type": e["type"], "variant": name,
                            "fade": round(params["fade"], 3),
                            "auto_on": params["fade"] >= restore.FADE_MIN, "pick": pick,
                            **{k: round(v, 2) for k, v in m.items()}})  # fmt: skip
            cast = "n/a" if np.isnan(m["cast"]) else f"{m['cast']:.1f}"  # no near-neutral midtones
            what = f"auto: {pick}" if name == "auto" else name
            label = f"{e['id']} {what}\ncast {cast} L {m['l_range']:.0f}"
            row.append(tile(out, label))
        sheets.setdefault(e["type"], []).append(row)
    with (manifest.parent / "numbers.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    sheets_dir.mkdir(parents=True, exist_ok=True)
    for kind, rows in sheets.items():
        img = cv2.cvtColor(sheet(rows), cv2.COLOR_RGB2BGR)
        cv2.imwrite(str(sheets_dir / f"{kind}.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 88])
    # tone_hue is circular: its median across prints means nothing, it stays per print in the CSV
    keys = ["fade", "cast", "clip_lo_pct", "clip_hi_pct", "l_range", "l_sd", "chroma",
            "tone_chroma", "hue_spread"]  # fmt: skip
    print("| type | variant | n | today on | " + " | ".join(keys) + " |")
    print("|---" * (len(keys) + 4) + "|")
    for kind in sheets:
        for name in VARIANTS:
            rs = [r for r in records if r["type"] == kind and r["variant"] == name]
            med = [f"{np.nanmedian([float(str(r[k])) for r in rs]):.2f}" for k in keys]
            on = sum(bool(r["auto_on"]) for r in rs)
            print(f"| {kind} | {name} | {len(rs)} | {on} | " + " | ".join(med) + " |")


if __name__ == "__main__":
    main(Path(sys.argv[1]), *(Path(a) for a in sys.argv[2:3]))
