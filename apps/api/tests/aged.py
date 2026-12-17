"""Synthetic aged prints for the restoration presets (m20 t03): a clean picture, the same picture
aged the way one print type ages, and what restoring it should give back. Unlike the real scans
in reports/20261214_0357_restore-presets/, these have a ground truth, so the before/after numbers
are exact. Sources: the test scene and a public-domain photo (fixtures/faces/SOURCES.md)."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import pyvips
from immascan_api import restore
from numpy.typing import NDArray
from test_restore import scene

Rgb = NDArray[np.float32]
PHOTO = Path(__file__).parent / "fixtures" / "faces" / "armstrong.jpg"


def photo() -> Rgb:
    bgr = cv2.imread(str(PHOTO))
    return np.asarray(bgr[..., ::-1] / np.float32(255), np.float32)


def grey(rgb: Rgb) -> Rgb:
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2Lab)
    lab[..., 1:] = 0
    return np.asarray(cv2.cvtColor(lab, cv2.COLOR_Lab2RGB), np.float32)


def toned(rgb: Rgb) -> Rgb:
    """A brown-toned print of `rgb` (sepia: one hue, chroma following lightness)."""
    g = grey(rgb).mean(2, keepdims=True)
    return np.concatenate([g * 0.96 + 0.04, g * 0.84 + 0.03, g * 0.64 + 0.02], 2).clip(0, 1)


@dataclass
class Aging:
    """How one print type ages (`age`), the preset that should restore it, its options and the
    reference a restored print is compared with (`want`, from the clean picture)."""

    age: Callable[[Rgb], Rgb]
    preset: restore.Preset
    want: Callable[[Rgb], Rgb]
    keep_tone: bool | None = None
    target: float = 5.0  # mean CIE76 ΔE to `want` a restored print stays under
    pick: restore.Preset | None = None  # what the automatic pick chooses, if not `preset`


AGINGS: dict[str, Aging] = {
    # dyes faded: blacks lifted, contrast and colour lost, a slight warm drift
    "faded": Aging(lambda c: c * [0.7, 0.68, 0.62] + [0.17, 0.16, 0.15], "faded", lambda c: c),
    # strong casts: the whole print pulled to yellow, or to magenta
    "yellowed": Aging(lambda c: c * [0.85, 0.8, 0.55] + [0.1, 0.09, 0.04], "cast", lambda c: c),
    "magenta": Aging(lambda c: c * [0.92, 0.62, 0.8] + [0.06, 0.0, 0.05], "cast", lambda c: c),
    # a dye faded more than the others (here cyan, so red rises): a power on its channel that the
    # stretch cannot undo, with that channel's black lifted (m25)
    "dye fade": Aging(
        lambda c: (c * 0.9 + 0.1) ** [0.55, 0.8, 1.0], "cast", lambda c: c, target=6.0
    ),
    # black and white: grey, flat and tinted by the paper
    "bw": Aging(lambda c: grey(c) * [0.66, 0.65, 0.6] + [0.18, 0.18, 0.17], "bw", grey),
    # sepia: toned and flat; restored with its tone kept, or to neutral grey
    "sepia": Aging(lambda c: toned(c) * 0.62 + 0.22, "sepia", toned, target=7.0),
    "sepia to neutral": Aging(lambda c: toned(c) * 0.62 + 0.22, "sepia", grey, keep_tone=False),
    # underexposed: everything dark (the deepest shadows are lost, so a looser target)
    "dark": Aging(lambda c: c * 0.35, "dark", lambda c: c, target=6.0, pick="faded"),
    # printed too dark: shadows and midtones sunk, the highlights still white, so no stretch helps
    "printed dark": Aging(lambda c: c**1.8, "dark", lambda c: c, pick="faded"),
}
# the automatic pick goes elsewhere (README trade-off: a dye-faded colour print with little colour
# of its own looks like a sepia print, and keeps its tone)
# a print printed too dark that still has its whites is not dark by the pick's measure, and Dark
# is never picked (user 2026-12-14): nothing is applied
KNOWN_MISSES = {("photo", "dye fade"): "sepia", ("photo", "printed dark"): None}
SOURCES: dict[str, Callable[[], Rgb]] = {"scene": scene, "photo": photo}


def restore_as(rgb: Rgb, preset: restore.Preset, keep_tone: bool | None) -> Rgb:
    """The preset applied to `rgb` as the render does it (8-bit master, the measuring copy)."""
    master = (np.clip(rgb, 0, 1) * 255 + 0.5).astype(np.uint8)
    unit = (master / np.float32(255)).astype(np.float32)
    colour = restore.ColourIn(preset=preset, keep_tone=keep_tone)
    params = restore.colour_params(unit, None, preset, keep_tone)
    x = restore.to_unit(pyvips.Image.new_from_array(master).copy(interpretation="srgb"))
    return np.asarray(restore.global_colour(x, colour, params).numpy() / 255, np.float32)


def delta_e(a: Rgb, b: Rgb) -> float:
    """Mean CIE76 ΔE."""
    la, lb = (cv2.cvtColor(np.clip(v, 0, 1).astype(np.float32), cv2.COLOR_RGB2Lab) for v in (a, b))
    return float(np.linalg.norm(la - lb, axis=2).mean())


def tone(rgb: Rgb) -> tuple[float, float]:
    """(Hue in degrees, chroma) of the mean a*/b*."""
    lab = cv2.cvtColor(np.clip(rgb, 0, 1).astype(np.float32), cv2.COLOR_RGB2Lab)
    a, b = lab[..., 1].mean(), lab[..., 2].mean()
    return float(np.degrees(np.arctan2(b, a))), float(np.hypot(a, b))


def chroma(rgb: Rgb) -> float:
    """Mean CIELAB chroma: how much colour is left (a neutral print has none)."""
    lab = cv2.cvtColor(np.clip(rgb, 0, 1).astype(np.float32), cv2.COLOR_RGB2Lab)
    return float(np.hypot(lab[..., 1], lab[..., 2]).mean())


def measure(source: str, kind: str) -> dict[str, float | str | None]:
    """Before/after numbers of one aged print: ΔE to the reference with its preset (`de_after`),
    with Faded colour as the baseline (`de_faded`) and with what automatic restoration applies
    (`de_auto`: the picked preset, or nothing), plus the colour and tone left and the pick."""
    a = AGINGS[kind]
    clean = SOURCES[source]()
    aged = np.clip(a.age(clean), 0, 1).astype(np.float32)
    out = restore_as(aged, a.preset, a.keep_tone)
    faded = restore_as(aged, "faded", None)
    auto = restore.ColourOut.model_validate(restore.auto_colour(aged))
    applied = restore_as(aged, auto.preset, auto.keep_tone) if auto.enabled else aged
    want = a.want(clean)
    (h1, c1), (hw, cw) = tone(out), tone(want)
    return {
        "source": source, "type": kind, "preset": a.preset, "auto": a.pick or a.preset,
        "pick": auto.pick.preset if auto.pick else None,
        "de_before": round(delta_e(aged, want), 2), "de_after": round(delta_e(out, want), 2),
        "de_faded": round(delta_e(faded, want), 2), "de_auto": round(delta_e(applied, want), 2),
        "target": a.target, "chroma_after": round(chroma(out), 2),
        "chroma_faded": round(chroma(faded), 2), "tone_want": round(cw, 1),
        "tone_after": round(c1, 1),
        "hue_shift": round(abs((h1 - hw + 180) % 360 - 180), 1) if cw > 2 else None,
    }  # fmt: skip
