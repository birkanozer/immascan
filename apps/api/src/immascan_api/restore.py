"""Restoration: the photo as shown (master + rotation + colour + dust), built from the master
and the settings on the photo row, and the job that caches it as a render version."""

import hashlib
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache, lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

import cv2
import numpy as np
import pyvips
from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, and_, inspect, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, object_session
from starlette.exceptions import HTTPException

from immascan_api import embeddings, imaging, jobs, lowmem, photo_meta
from immascan_api.auth import require_session, with_room
from immascan_api.config import Settings
from immascan_api.db import Db, make_engine, new_id
from immascan_api.models import (
    Album,
    ExportHash,
    Job,
    JobStatus,
    Photo,
    PhotoOriginal,
    Scan,
    Setting,
)

log = logging.getLogger(__name__)
GAMMA = (0.6, 1.6)  # per-channel midtone correction limits
PCT = (0.5, 99.5)  # stretch end points: percentiles of the picture
CLAHE_CLIP = 1.5
RENDER_Q = 95  # an export at another quality re-encodes the render: keep the loss small
# Render versions (m13): photos/<id>/versions/<key>.jpg, key = hash of what makes the pixels.
PIPELINE = 1  # bump when the same settings give other pixels: old versions are then never reused
VERSIONS_PER_PHOTO = 6  # disk bound: the newest this many files per photo (~3-10 MB each)
VERSION_DAYS = 5  # default: versions other than the current one go this long after a photo is done


class AdvancedIn(BaseModel):
    """Overrides of the steps `colour_params` computes; None leaves a step automatic. Ranges are
    the ones the pipeline is built for (GAMMA, the percentile and level windows below)."""

    model_config = ConfigDict(extra="forbid")
    black_pct: Annotated[float, Field(ge=0, le=10)] | None = (
        None  # stretch: low end point percentile
    )
    white_pct: Annotated[float, Field(ge=90, le=100)] | None = None  # stretch: high end point
    balance: Annotated[int, Field(ge=0, le=100)] | None = (
        None  # share of the paper-border white lift
    )
    gamma_r: Annotated[float, Field(ge=GAMMA[0], le=GAMMA[1])] | None = None  # per-channel midtones
    gamma_g: Annotated[float, Field(ge=GAMMA[0], le=GAMMA[1])] | None = None
    gamma_b: Annotated[float, Field(ge=GAMMA[0], le=GAMMA[1])] | None = None
    l_black: Annotated[float, Field(ge=0, le=40)] | None = None  # LAB lightness that becomes black
    l_white: Annotated[float, Field(ge=60, le=100)] | None = (
        None  # LAB lightness that becomes white
    )
    clahe_clip: Annotated[float, Field(ge=0.5, le=5)] | None = None  # local contrast clip limit
    lift: Annotated[float, Field(ge=0.5, le=1)] | None = None  # midtone lift: L gamma, 1 = none


Preset = Literal["faded", "bw", "sepia", "cast", "dark"]
DefaultPreset = Preset | Literal["auto"]  # "auto": picked per photo (`pick_preset`)
KeepTone = Literal[
    "preset", "always", "never"
]  # the default for `ColourIn.keep_tone` of new photos


class ColourIn(BaseModel):
    """Sent whole: a field left out takes its default (`enabled` true), not the stored value."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = True  # FR-13 on; new photos: by the automatic pick when it is on (auto_colour)
    strength: Annotated[int, Field(ge=0, le=100)] = 100
    clahe: bool = False
    advanced: AdvancedIn = Field(default_factory=AdvancedIn)
    preset: Preset = "faded"
    keep_tone: bool | None = None  # None: the preset's own (only Sepia keeps its tone)


Reason = Literal["dark", "toned", "grey", "cast", "faded", "drift", "fine"]


class Pick(BaseModel):
    """The automatic choice for a print and the measurements behind it (`pick_preset`), so the
    UI can say why; `preset` None means nothing needed correcting (reason "fine")."""

    preset: Preset | None
    reason: Reason
    keep_tone: bool  # a toned monochrome print: whatever the preset, its tone stays
    lightness: float  # mean LAB L of the picture
    white: float  # its 99th percentile: how white the whites still are
    chroma: float  # mean LAB chroma
    hue_spread: float  # 0: one hue (monochrome or a cast), about 0.5: a normal colour scene
    variety: float  # mean a*/b* distance from the overall tint: the print's own colours
    tone: float  # chroma of the mean a*/b*: how strongly the print leans to one hue
    tone_hue: float  # that hue, degrees (sepia browns are 40-100)
    cross: float | None = None  # mean a*/b* distance across that hue (None: picked before m25)
    fade: float  # the fade score of `colour_params`
    limits: dict[str, float] = Field(default_factory=lambda: dict(LIMITS))  # thresholds it met


class ColourOut(ColourIn):
    """What is stored and shown: the settings plus the automatic pick, which only the server
    writes (a client's copy is ignored) and which edits keep."""

    pick: Pick | None = None


class DustIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False  # FR-14: opt-in
    approved: bool = False  # the user has seen (and maybe edited) the mask
    method: Literal["auto", "telea"] = "auto"


class DustOut(DustIn):
    mask: bool = False  # dustmask.png exists (detected or saved), set by the server only


STATS_PIXELS = 1_000_000  # colour statistics come from a copy this size
MAX_GAIN = 3.0  # a badly faded channel is stretched at most this much (noise)
MAX_AB_SHIFT = 8.0  # residual cast removed in LAB, ΔE units
FADE_MIN = 0.09  # fade score from which colour restoration is on by default
LIFTED_BLACK = (0.025, 0.25)  # darkest channel's 0.5th percentile (0..1) on a faded print
MONO_CHROMA = 6.0  # mean Lab chroma after the stretch below which a print is monochrome
CAST_DEAD_ZONE = 12.0  # chroma of the near-neutral midtones that is the scene, not a cast
MAX_PAPER_GAIN = 1.5  # a yellowed border lifts blue at most this much
GENTLE = (0.1, 99.9)  # end points of the newer presets: a faded print's stretch clips 1-3 % an end
LIFT_TO = 0.40  # Dark: the median lightness is lifted to this (0..1) (0.45 overshot a plain
# underexposure, whose stretch alone restores a median near 0.4: m25) ...
MAX_LIFT = 0.5  # ... by an L gamma no stronger than this
LIFT_TOE = 0.08  # below this lightness (0..1) the lift is a straight line (noise, table)


class PresetSpec(BaseModel):
    pct: tuple[float, float] = PCT  # per-channel stretch end points
    l_pct: tuple[float, float] = PCT  # lightness levels end points
    dead_zone: float = CAST_DEAD_ZONE
    max_ab: float = MAX_AB_SHIFT
    grey: bool = False  # neutralised means no colour at all (black and white, sepia to neutral)
    keep_tone: bool = False
    lift: bool = False  # midtone lift on L (Dark)
    grey_world: bool = False  # channel gamma from the whole picture, not its near-neutral fifth


PRESETS = {
    "faded": PresetSpec(),  # the original algorithm, unchanged
    "bw": PresetSpec(pct=GENTLE, l_pct=GENTLE, dead_zone=0, grey=True),
    "sepia": PresetSpec(pct=GENTLE, l_pct=GENTLE, dead_zone=0, grey=True, keep_tone=True),
    # a dye fade is a per-channel power the stretch cannot undo; the near-neutral fifth of a
    # strongly cast print is often a scene colour (a sky gone grey), the whole picture is not
    # (m25: reports/20261217_0727_presets)
    "cast": PresetSpec(l_pct=GENTLE, max_ab=20, grey_world=True),
    "dark": PresetSpec(pct=GENTLE, l_pct=GENTLE, lift=True),
}


def to_unit(img: pyvips.Image) -> pyvips.Image:
    """3-band float 0..1 sRGB of any master: 8 or 16 bit, grey or colour, alpha dropped."""
    deep = img.format == "ushort"
    img = img.colourspace("rgb16" if deep else "srgb")
    return img.extract_band(0, n=3).cast("float") / (65535 if deep else 255)


IN_MEMORY = 8 << 20  # bytes: smaller pictures spare the SD card (VIPS_DISC_THRESHOLD in `lowmem`)


def _pixels(img: pyvips.Image) -> NDArray[np.uint8]:
    """A writable copy of an 8-bit photo. In low-memory mode a large one lies in an unlinked file in
    TMPDIR, whose pages the kernel can drop, as libvips' own do: 24 megapixels are 72 MB."""
    if not lowmem.active() or img.width * img.height * img.bands < IN_MEMORY:
        return np.asarray(img.numpy())
    with tempfile.TemporaryFile() as f:
        img.write_to_target(pyvips.Target.new_to_descriptor(f.fileno()), ".raw")
        shape = (img.height, img.width, img.bands)[: 2 if img.bands == 1 else 3]
        return np.asarray(np.memmap(f, np.uint8, "r+", shape=shape))


Box = tuple[int, int, int, int]  # top, bottom, left, right margins in px


def inset(rgb: NDArray[np.float32]) -> tuple[Box, NDArray[np.float32] | None]:
    """(Margins of the picture inside the print's paper border and caption, the paper
    colour or None). The
    border is the rows and columns from each side where most pixels match the outer ring's
    colour, at most 20 % a side; it counts as paper only if it is light, nearly grey and found
    on at least three sides (a sky reaching the edge is none)."""
    h, w = rgb.shape[:2]
    ring = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
    edge = np.median(ring, axis=0)
    near = imaging.distance(rgb, edge) < 0.08
    cuts = []
    for frac, n in ((near.mean(1), h), (near.mean(1)[::-1], h), (near.mean(0), w),
                    (near.mean(0)[::-1], w)):  # fmt: skip
        k = int(np.argmin(frac >= 0.6)) if (frac < 0.6).any() else 0
        cuts.append(min(k, n // 5))
    lab = cv2.cvtColor(edge.reshape(1, 1, 3).astype(np.float32), cv2.COLOR_RGB2Lab)[0, 0]
    paper = sum(c > 0 for c in cuts) >= 3 and lab[0] > 75 and np.hypot(*lab[1:]) < 30
    top, bottom, left, right = (c + n // 50 for c, n in zip(cuts, (h, h, w, w), strict=True))
    return (top, bottom, left, right), edge if paper else None


def colour_params(
    rgb: NDArray[np.float32],
    adv: AdvancedIn | None = None,
    preset: Preset = "faded",
    keep_tone: bool | None = None,
) -> dict[str, Any]:
    """Correction for a downscaled photo (float 0..1 RGB), applied by `apply_colour`:
    per-channel percentile stretch (lo, hi); neutral balance, a gain that makes the paper
    border white (prints without one get none: grey-world would take a warm pavement or a
    blue sea for a cast); per-channel gamma that makes the near-neutral midtones grey (black
    and white stay put); then LAB levels: L stretch and a residual a/b shift. `adv` overrides
    single steps (end point percentiles, balance share, gamma, L levels); later steps are
    computed from the overridden earlier ones. The preset (PRESETS) sets end points, how much
    cast is removed, whether colour goes entirely (`grey`) and a midtone lift; keeping the tone
    stretches all channels alike and skips the neutral steps (balance, gamma, a/b shift)."""
    adv = adv or AdvancedIn()
    spec = PRESETS[preset]
    keep = spec.keep_tone if keep_tone is None else keep_tone
    (top, bottom, left, right), paper = inset(rgb)
    h, w = rgb.shape[:2]
    px = rgb[top : h - bottom, left : w - right].reshape(-1, 3)
    ends = (
        spec.pct[0] if adv.black_pct is None else adv.black_pct,
        (spec.pct[1] if adv.white_pct is None else adv.white_pct),
    )
    # a channel at a time: np.percentile copies what it is given
    lo, hi = (np.array([np.percentile(px[:, c], q) for c in range(3)]) for q in ends)
    # dyes fading unevenly: channel end points drift apart; uniformly low highs are exposure
    drift = max(np.ptp(hi), 2 * np.ptp(lo))
    # fading lightens every dye, so no channel keeps its black; but a print with nothing dark
    # at all is a high-key scene (sky over sand, snow), not a fade
    lifted = LIFTED_BLACK[0] <= lo.min() <= LIFTED_BLACK[1]
    mid = (lo + hi) / 2
    span = np.maximum(hi - lo, 1 / MAX_GAIN)
    lo, hi = np.minimum(lo, mid - span / 2), np.maximum(hi, mid + span / 2)
    if keep:  # one stretch for all channels: their balance, the tone, stays
        lo, hi = np.full(3, lo.min()), np.full(3, hi.max())
    gain = np.ones(3)
    if paper is not None and not keep:
        white = np.clip((paper - lo) / (hi - lo), 0.05, 1)
        gain = np.clip(white.max() / white, 1, MAX_PAPER_GAIN)
    yellowed = gain.max() - 1  # a paper border needing a lift is itself a sign of age
    if adv.balance is not None:
        gain = gain ** (adv.balance / 100)

    def balanced(part: NDArray[np.float32]) -> NDArray[Any]:  # stretched, then the gain
        return np.asarray(np.clip(np.clip((part - lo) / (hi - lo), 0, 1) * gain, 0, 1))

    # toned or black-and-white: the stretch leaves (nearly) no colour, and toning is no fade
    mono = (
        float(np.hypot(*_lab(balanced(px[:: max(1, len(px) // 20000)]))[:, 1:].T).mean())
        < MONO_CHROMA
    )
    fade = 0.0 if mono else max(yellowed, drift if lifted else 0.0)
    gamma, share = (np.ones(3), 0.0) if keep else _cast(px, balanced, spec.dead_zone)
    if spec.grey_world and not keep:
        gamma = _grey_world(px, balanced)
    for c, g in enumerate((adv.gamma_r, adv.gamma_g, adv.gamma_b)):
        if g is not None:
            gamma[c] = g
    lab = _lab_by(px, lambda part: balanced(part) ** gamma)
    l_lo, l_hi = np.percentile(lab[:, 0], spec.l_pct)
    l_lo, l_hi = min(l_lo, 50 - 50 / MAX_GAIN), max(l_hi, 50 + 50 / MAX_GAIN)
    l_lo, l_hi = adv.l_black if adv.l_black is not None else l_lo, adv.l_white or l_hi
    grey = _neutral_mask(lab)
    sat = 0.0 if spec.grey and not keep else 1.0
    ab = -share * np.median(lab[grey, 1:], axis=0) if grey.any() and sat else np.zeros(2)
    lift = 1.0
    if spec.lift:  # the gamma that takes the median lightness after the levels to LIFT_TO
        median = np.clip((np.median(lab[:, 0]) - l_lo) / (l_hi - l_lo), 0.01, 0.99)
        lift = float(np.clip(np.log(LIFT_TO) / np.log(median), MAX_LIFT, 1))
    lift = lift if adv.lift is None else adv.lift
    return {
        "lo": lo.tolist(), "hi": hi.tolist(), "gain": gain.tolist(), "gamma": gamma.tolist(),
        "l": [float(l_lo), float(l_hi)], "ab": np.clip(ab, -spec.max_ab, spec.max_ab).tolist(),
        "fade": float(fade), "lift": lift, "sat": sat, "keep": keep,
    }  # fmt: skip


def _lab(x: NDArray[Any]) -> NDArray[np.float32]:
    lab = cv2.cvtColor(x.reshape(-1, 1, 3).astype(np.float32), cv2.COLOR_RGB2Lab)
    return np.asarray(lab.reshape(-1, 3), np.float32)


Step = Callable[[NDArray[np.float32]], NDArray[Any]]  # pixels (n x 3) in, pixels out


def _parts(px: NDArray[np.float32]) -> Iterator[slice]:
    """A photo's pixels in parts: a float64 temporary of all of them takes up to ~90 MB (m34)."""
    return (slice(i, i + imaging.CHUNK) for i in range(0, len(px), imaging.CHUNK))


def _lab_by(px: NDArray[np.float32], step: Step) -> NDArray[np.float32]:
    """`_lab(step(px))`, part by part."""
    out = np.empty_like(px)
    for part in _parts(px):
        out[part] = _lab(step(px[part]))
    return out


def _neutral_mask(lab: NDArray[np.float32]) -> NDArray[np.bool_]:
    """The least colourful fifth of the midtones (shadows are noisy, highlights clipped):
    where a cast shows. Empty if too few."""
    mid = (lab[:, 0] > 40) & (lab[:, 0] < 85)
    if mid.sum() < 100:
        return np.zeros(len(lab), bool)
    chroma = np.hypot(lab[:, 1], lab[:, 2])
    return np.asarray(mid & (chroma <= min(np.percentile(chroma[mid], 20), 30)))


def _cast(
    px: NDArray[np.float32], step: Step, dead_zone: float = CAST_DEAD_ZONE
) -> tuple[NDArray[np.float64], float]:
    """(Per-channel gamma that makes the near-neutral midtones of `step(px)` grey, the share of it
    to use).
    Scenes have a tint of their own (a warm pavement, the light off a sea), so a cast within
    `dead_zone` of grey is left alone and only the excess over it is corrected."""
    lab = _lab_by(px, step)
    grey = _neutral_mask(lab)
    if not grey.any():
        return np.ones(3), 0.0
    cast = float(np.hypot(*np.median(lab[grey, 1:], axis=0)))
    share = max(0.0, cast - dead_zone) / max(cast, 1e-6)
    # least squares over the grey pixels: x_c ** gamma_c ≈ their channel mean
    x = step(px[grey])
    lx = np.log(np.clip(x, 0.02, 1))
    lg = np.log(np.clip(x.mean(1), 0.02, 1))[:, None]
    gamma = np.clip((lx * lg).sum(0) / (lx * lx).sum(0), *GAMMA)
    return gamma**share, share


def _grey_world(px: NDArray[np.float32], step: Step) -> NDArray[np.float64]:
    """Per-channel gamma that gives every channel of `step(px)` the same geometric mean (their
    common one): a dye that faded more than the others is a power on its channel, so this
    undoes it."""
    total = None
    for part in _parts(px):  # the sum goes on as the first row: the same additions, in order
        rows = np.log(np.clip(step(px[part]), 0.02, 1))
        total = (rows if total is None else np.vstack([total, rows])).sum(0)
    logs = np.asarray(total) / len(px)
    return np.asarray(np.clip(logs.mean() / logs, *GAMMA), np.float64)


DARK_L = 32.0  # mean lightness below which a print is dark (underexposed or a dark scene)
# (user 2026-12-14: on dark prints Faded colour looked better than Dark, which stays manual)
MONO_SPREAD = 0.1  # hue spread below which the colourful pixels share one hue ...
MONO_VARIETY = 13.0  # ... and colour variety (mean a*/b* distance from the tint) below which
# the print has no colours of its own under that hue (a yellowed colour print has)
MONO_CROSS = 4.5  # ... nor across it: a toned print's colours lie on its hue's line (only the
# chroma varies; real sepia 1.2-3.8), a yellowed colour portrait's leave it (5.4) (m25)
SEPIA_TONE = 6.5  # tone (chroma of the mean a*/b*) from which a one-hue print is toned
SEPIA_HUES = (40.0, 100.0)  # the hue angles of sepia, brown and yellowed prints
CAST_TONE = 12.0  # a one-hue print this tinted, outside the sepia hues, is a colour cast
CAST_CHROMA = 40.0  # mean chroma of a one-hue print that is a tinted colour print, not a sepia
# card (strongly toned cards reach 28 out of sample, yellow-cast colour prints 48-52)
FADED_WHITE = 87.5  # 99th percentile lightness below which the whites have gone grey ...
FADED_CHROMA = 20.0  # ... in a print that lost colour too (a vivid scene may lack whites)


LIMITS: dict[str, float] = {  # sent with each pick, so the UI quotes the numbers the rules used
    "dark": DARK_L, "sepia_tone": SEPIA_TONE, "sepia_hue_from": SEPIA_HUES[0],
    "sepia_hue_to": SEPIA_HUES[1], "cast_tone": CAST_TONE, "cast_chroma": CAST_CHROMA,
    "faded_white": FADED_WHITE, "faded_chroma": FADED_CHROMA, "fade": FADE_MIN,
    "mono_cross": MONO_CROSS,
}  # fmt: skip


def pick_preset(rgb: NDArray[np.float32]) -> Pick:
    """The preset for a print (float 0..1 RGB, the measuring copy), decided on the picture
    inside its paper border, first rule that holds: dark (mean lightness below DARK_L) gets
    Faded colour, never Dark (that preset is the user's to pick); one hue (hue spread below
    MONO_SPREAD, little colour variety along or across it, MONO_CROSS): mostly colour (CAST_CHROMA)
    or a strong tint outside the sepia hues (CAST_TONE) is a cast, a sepia hue at least
    SEPIA_TONE strong is toned, else grey; a colour print leaning to one hue as a whole
    (CAST_TONE) is a cast; one whose whites went grey while its colours faded (FADED_WHITE,
    FADED_CHROMA) or with the fade score of `colour_params` is faded; else nothing (a vivid
    scene has much colour but no overall tone). The README table mirrors these rules.
    shortcut: thresholds rest on 51 real archive scans (reports/20261214_0357_restore-presets)
    and synthetic prints, upgrade with more real home scans."""
    (top, bottom, left, right), _ = inset(rgb)
    h, w = rgb.shape[:2]
    px = rgb[top : h - bottom, left : w - right].reshape(-1, 3)
    lab = _lab(px[:: max(1, len(px) // 200_000)])
    del px  # `colour_params` below makes its own
    a, b = lab[:, 1], lab[:, 2]
    chroma = np.hypot(a, b)
    hue = np.arctan2(b[chroma > 10], a[chroma > 10])
    # too few colourful pixels for a hue: grey, as monochrome as it gets
    spread = 1 - np.hypot(np.cos(hue).mean(), np.sin(hue).mean()) if hue.size >= 100 else 0.0
    theta = np.arctan2(b.mean(), a.mean())
    tone_hue = float(np.degrees(theta) % 360)
    variety = float(np.hypot(a - a.mean(), b - b.mean()).mean())
    m = {
        "lightness": float(lab[:, 0].mean()),
        "white": float(np.percentile(lab[:, 0], 99)),
        "chroma": float(chroma.mean()),
        "hue_spread": float(spread),
        "variety": variety,
        "tone": float(np.hypot(a.mean(), b.mean())),
        "tone_hue": tone_hue,
        "cross": float(np.abs(b * np.cos(theta) - a * np.sin(theta)).mean()),
        "fade": float(colour_params(rgb)["fade"]),
    }
    mono = spread < MONO_SPREAD and variety < MONO_VARIETY and m["cross"] < MONO_CROSS
    sepia_hue = SEPIA_HUES[0] <= tone_hue <= SEPIA_HUES[1]
    keep = mono and m["chroma"] < CAST_CHROMA and sepia_hue and m["tone"] >= SEPIA_TONE
    preset: Preset | None
    reason: Reason
    if m["lightness"] < DARK_L:  # Faded colour, as it is: no tone kept, nothing lifted
        preset, reason, keep = "faded", "dark", False
    elif mono and (m["chroma"] >= CAST_CHROMA or (not sepia_hue and m["tone"] >= CAST_TONE)):
        preset, reason = "cast", "cast"
    elif keep:
        preset, reason = "sepia", "toned"
    elif mono:
        preset, reason = "bw", "grey"
    elif m["tone"] >= CAST_TONE:  # a colour picture pulled to one hue as a whole
        preset, reason = "cast", "cast"
    elif m["white"] < FADED_WHITE and m["chroma"] < FADED_CHROMA:
        preset, reason = "faded", "faded"
    elif m["fade"] >= FADE_MIN:  # lifted blacks with drifted channels, or a yellowed border
        preset, reason = "faded", "drift"
    else:
        preset, reason = None, "fine"
    return Pick.model_validate({"preset": preset, "reason": reason, "keep_tone": keep, **m})


def apply_colour(
    x: pyvips.Image, p: dict[str, Any], clahe: bool, clip: float = CLAHE_CLIP
) -> pyvips.Image:
    """`colour_params` on the full image (float 0..1 RGB in, 8-bit sRGB out)."""
    lo, hi = np.array(p["lo"]), np.array(p["hi"])
    y = ((x - lo.tolist()) / (hi - lo).tolist()).clamp(min=0, max=1)
    y = ((y * p["gain"]).clamp(min=0, max=1) ** p["gamma"] * 255).copy(interpretation="srgb")
    lab = y.colourspace("lab")
    l_lo, l_hi = p["l"]
    light = ((lab[0] - l_lo) * (100 / (l_hi - l_lo))).clamp(min=0, max=100)
    if p["lift"] != 1:  # a gamma with a straight toe: x ** 0.5 is too steep at black to tabulate
        x, g = light / 100, p["lift"]
        light = (x < LIFT_TOE).ifthenelse(x * LIFT_TOE ** (g - 1), x**g) * 100
    sat: Any = p["sat"]
    if clahe:  # on L only (per RGB channel it shifts colours); uint8 L of one photo, not a page
        l8 = _pixels((light * 2.55).cast("uchar"))
        cv2.createCLAHE(clipLimit=clip, tileGridSize=(8, 8)).apply(l8, l8)
        light = pyvips.Image.new_from_array(l8).cast("float") / 2.55
    lab = light.bandjoin([lab[1] * sat + p["ab"][0], lab[2] * sat + p["ab"][1]])
    lab = lab.copy(interpretation="lab")
    if p["keep"]:
        return _into_gamut(lab)
    return lab.colourspace("srgb")


def _into_gamut(lab: pyvips.Image) -> pyvips.Image:
    """Lab to 8-bit sRGB keeping the full chroma of a kept tone wherever sRGB holds it (the look
    the user chose, 2026-12-14); a colour outside is moved toward the grey of its luminance just
    far enough, so near black and white the tone thins instead of a channel clipping (m25:
    clipped ends on strongly toned prints, and a preview table that missed them). The move is
    in gamma-encoded sRGB: in linear light it is too steep near black for the preview table."""

    def encode(v: pyvips.Image) -> pyvips.Image:  # the sRGB curve, extended past 0 and 1
        return (v <= 0.0031308).ifthenelse(v * 12.92, 1.055 * v ** (1 / 2.4) - 0.055)

    rgb = lab.colourspace("scrgb")  # linear float, not clipped
    y = encode(rgb.recomb([[0.2126, 0.7152, 0.0722]]))  # the grey of the same luminance
    d = encode(rgb) - y
    room = (y + d > 1).ifthenelse((1 - y) / d, (y + d < 0).ifthenelse(-y / d, 1))
    t = room[0].bandrank([room[1], room[2]], index=0).clamp(min=0, max=1)  # the least room
    out = ((y + d * t) * 255 + 0.5).clamp(min=0, max=255)
    return out.cast("uchar").copy(interpretation="srgb")


MASK_LONG_SIDE = 3000  # dust is found and edited at most at this size (~500 dpi on 6x4")
# ... in low-memory mode: at 3000 the search ran out of memory on a Zero 2 W (m34)
MASK_LEAN_SIDE = 2000
MIN_CONTRAST = 20  # a speck differs from its surroundings by at least this (8-bit levels)
SPECK_CHROMA = 18.0  # mean Lab chroma above which a speck is coloured detail
EDGE = 10.0  # gradient (levels/px) of the speck-free picture that marks real detail
LARGE = 15  # px at full res: a defect thicker than this goes to MI-GAN (auto)
MIGAN = "migan_pipeline_v2.onnx"  # not in git: fetched by the image build / scripts/dev_models.sh
MIGAN_SHA256 = "6f1f3530a1a2324b19752018ce756088b07973cda8d7d890034ace5c8a48c40b"


def detect_dust(rgb: NDArray[np.uint8]) -> NDArray[np.uint8]:
    """Mask (255 = defect) of dust specks and hairs on a photo at mask size: black and white
    top-hats (features narrower than the kernel) that stand out from the local texture, minus
    those on an edge of the picture with the specks removed (outlines, eyelashes, text) and,
    on a bordered print, the paper border and its caption. Dilated by 1 px."""
    lum = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    k = max(15, round(max(lum.shape) / 120)) | 1  # 2-3x the largest speck
    hit = _outliers(np.asarray(lum, np.uint8), k)
    clean = cv2.medianBlur(lum, k).astype(np.float32)
    # in place, here and in `_outliers`: each of these takes 11 MB
    grad, down = cv2.Sobel(clean, cv2.CV_32F, 1, 0), cv2.Sobel(clean, cv2.CV_32F, 0, 1)
    del clean
    np.hypot(grad, down, out=grad)
    del down
    edge = cv2.dilate((grad / 8 > EDGE).astype(np.uint8), np.ones((3, 3), np.uint8))
    del grad
    count, labels, stats, _ = cv2.connectedComponentsWithStats(hit, connectivity=8)
    on = labels > 0  # few pixels: only theirs are measured
    own = np.asarray(labels[on], np.intp)
    on_edge = np.bincount(own, weights=edge[on], minlength=count) > 0
    # dust, lint and emulsion pits are grey, black or white; a small coloured shape is detail
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2Lab)[on].astype(np.float32)
    chroma = np.hypot(lab[:, 1] - 128, lab[:, 2] - 128)
    area = np.maximum(stats[:, cv2.CC_STAT_AREA], 1)
    colourful = np.bincount(own, weights=chroma, minlength=count) / area > SPECK_CHROMA
    keep = ~on_edge & ~colourful & (stats[:, cv2.CC_STAT_AREA] <= lum.size // 200)
    keep[0] = False
    mask = keep[labels].astype(np.uint8)
    del labels, on
    (top, bottom, left, right), paper = inset(np.asarray(rgb / np.float32(255), np.float32))
    if paper is not None:
        h, w = mask.shape
        inner = np.zeros_like(mask)
        inner[top : h - bottom, left : w - right] = 1
        mask &= inner
    return np.asarray(cv2.dilate(mask, np.ones((3, 3), np.uint8)) * 255, np.uint8)


def _outliers(lum: NDArray[np.uint8], k: int) -> NDArray[np.uint8]:
    """1 where a feature narrower than `k` px stands out from the texture around it."""
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    dark = cv2.morphologyEx(lum, cv2.MORPH_BLACKHAT, kernel)
    light = cv2.morphologyEx(lum, cv2.MORPH_TOPHAT, kernel)
    peak = np.maximum(dark, light)
    del dark, light
    capped = np.asarray(peak, np.float32)
    np.minimum(capped, 2 * MIN_CONTRAST, out=capped)  # so a speck barely raises its own bar
    # a speck is an outlier among its neighbours' top-hat values; grain, foliage and fabric
    # give many similar ones (high local deviation), so the bar rises with the texture
    win = (61, 61)
    mean = np.asarray(cv2.blur(capped, win), np.float32)
    np.square(capped, out=capped)
    bar = np.asarray(cv2.blur(capped, win), np.float32)
    del capped
    bar -= mean * mean
    np.sqrt(np.maximum(bar, 0, out=bar), out=bar)  # the deviation
    bar *= 6
    bar += mean
    hit = (peak > np.maximum(bar, MIN_CONTRAST, out=bar)).astype(np.uint8)
    del bar, mean
    hit &= (cv2.blur(hit.astype(np.float32), win) < 0.02).astype(np.uint8)  # isolated only
    return np.asarray(hit, np.uint8)


def _migan_ok() -> bool:
    """Not in low-memory mode: a run takes ~350 MB on its own, more than a Zero 2 W has (m34)."""
    return not lowmem.active() and _migan_there()


def _migan_there() -> bool:
    path = imaging.weights_file(MIGAN)
    return path is not None and _pinned(path)


@cache
def _pinned(path: Path) -> bool:  # weights are read once per file, not per render
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == MIGAN_SHA256


@cache
def _migan() -> Any:
    import onnxruntime as ort  # only when needed: ~40 MB the API process need not hold

    path = imaging.weights_file(MIGAN)
    if path is None or not _pinned(path):  # inpaint checks first; a swap in between is refused
        raise RuntimeError("mi-gan weights do not match their pinned sha256")
    opts = lowmem.ort_options(2)  # Pi: leave cores to the rest
    opts.enable_mem_pattern = False  # a second patch of the same size would take 400 MB more
    return ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])


def migan(rgb: NDArray[np.uint8], hole: NDArray[np.bool_]) -> NDArray[np.uint8]:
    """MI-GAN on a patch (the pipeline crops around the hole, works at 512 px and blends);
    only the hole's pixels are taken from it."""
    out = (
        _migan()
        .run(
            None,
            {
                "image": rgb.transpose(2, 0, 1)[None],
                "mask": np.where(hole, 0, 255).astype(np.uint8)[None, None],  # 0 = fill
            },
        )[0][0]
        .transpose(1, 2, 0)
    )
    return np.where(hole[..., None], out, rgb)


TILE = 1024  # px: the largest patch. MI-GAN works at 512 inside, but takes 2-8 GB for a huge one


OVER = 32  # px past its own part that a patch fills too: MI-GAN blends the edge of a hole with
# what is there, which must be the filled picture and not the scratch


def _cells(
    box: tuple[int, int, int, int], pad: int, grown: int, w: int, h: int
) -> tuple[list[tuple[int, int, int, int]], int]:
    """How a defect in `box` is filled: the parts it is cut into, and how much of the photo around
    each is shown with it. In one piece with `pad` around it, with less when that is too much. One
    longer than half a TILE is walked along: each part sees the end of those filled before it."""
    x0, y0, x1, y1 = box

    def whole(pad: int) -> tuple[int, int, int, int]:
        return max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)

    a, b, c, d = whole(pad)
    if max(c - a, d - b) <= TILE:
        return [(a, b, c, d)], 0
    if (side := max(x1 - x0, y1 - y0)) <= TILE // 2:
        return [whole((TILE - side) // 2)], 0
    a, b, c, d = whole(grown)
    step = TILE // 2
    parts = [
        (x, y, min(c, x + step), min(d, y + step))
        for y in range(b, d, step)
        for x in range(a, c, step)
    ]
    return parts, TILE // 4


def inpaint(rgb: NDArray[np.uint8], mask: NDArray[np.uint8], method: str) -> NDArray[np.uint8]:
    """Fill the mask's defects in the full-res photo, in place, each on patches around it (never
    larger than TILE): Telea for specks and hairs, MI-GAN for thicker defects (auto).
    Pixels outside the (upscaled, dilated) mask are never changed."""
    h, w = rgb.shape[:2]
    scale = w / mask.shape[1]
    count, labels, stats, _ = cv2.connectedComponentsWithStats((mask > 127).astype(np.uint8))
    learned = method == "auto" and _migan_ok()
    if method == "auto" and not learned:
        why = "missing or not the pinned file"
        if lowmem.active():
            why = "not used in low-memory mode"
        log.warning("MI-GAN weights %s %s: Telea fills all", MIGAN, why)
    grow = np.ones((2 * int(scale) + 1,) * 2, np.uint8)  # covers the upscaling's rounding
    for i in range(1, count):
        x, y, bw, bh, _ = stats[i]
        x0, y0, x1, y1 = (round(v * scale) for v in (x, y, x + bw, y + bh))
        own = np.pad((labels[y : y + bh, x : x + bw] == i).astype(np.uint8), 1)
        # thickness, not the bounding box: a long diagonal hair is still thin
        thick = 2 * cv2.distanceTransform(own, cv2.DIST_L2, 3).max() * scale > LARGE
        pad = max(16, 2 * max(x1 - x0, y1 - y0)) if thick else 16
        cells, margin = _cells((x0, y0, x1, y1), pad, int(scale), w, h)
        for cx0, cy0, cx1, cy1 in cells:
            px0, py0 = max(0, cx0 - margin), max(0, cy0 - margin)
            px1, py1 = min(w, cx1 + margin), min(h, cy1 + margin)
            rows = np.minimum((np.arange(py0, py1) / scale).astype(int), mask.shape[0] - 1)
            cols = np.minimum((np.arange(px0, px1) / scale).astype(int), mask.shape[1] - 1)
            sub = (labels[np.ix_(rows, cols)] == i).astype(np.uint8)  # nearest-neighbour upscale
            hole = cv2.dilate(sub, grow).astype(bool)
            hole[: cy0 - py0] = False  # filled by the cells before
            hole[: cy1 - py0, : cx0 - px0] = False
            if not hole[cy0 - py0 : cy1 - py0, cx0 - px0 : cx1 - px0].any():
                continue
            patch = np.ascontiguousarray(rgb[py0:py1, px0:px1])
            if thick and learned:
                filled: NDArray[Any] = migan(patch, hole)
            else:
                filled = cv2.inpaint(patch, hole.astype(np.uint8), 3, cv2.INPAINT_TELEA)
            hole[cy1 + OVER - py0 :] = False
            hole[:, cx1 + OVER - px0 :] = False
            rgb[py0:py1, px0:px1] = np.where(hole[..., None], filled, patch)
    return rgb


def mask_path(data: Path, photo: Photo) -> Path:
    return data / "photos" / photo.id / "dustmask.png"


HASH_SIDE = 256  # hashes come from the render at this size
DUPLICATE, POSSIBLE = 6, 12  # pHash Hamming distance limits (FR-17)
DHASH_AGREES = 10  # a "duplicate" also needs the dHash this close


def hashes(rgb: NDArray[np.uint8]) -> tuple[str, str]:
    """(pHash, dHash) as 16 hex digits of the photo as shown: grey, equalised (colour and
    strength settings barely move them), the central 90 % (borders and crop edges vary)."""
    grey = cv2.equalizeHist(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY))
    h, w = grey.shape
    grey = grey[h // 20 : h - h // 20, w // 20 : w - w // 20]
    dct = cv2.dct(cv2.resize(grey, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32))
    low = dct[:8, :8].ravel()
    small = cv2.resize(grey, (9, 8), interpolation=cv2.INTER_AREA).astype(np.int16)
    phash, dhash = low > np.median(low), (small[:, 1:] > small[:, :-1]).ravel()
    return np.packbits(phash).tobytes().hex(), np.packbits(dhash).tobytes().hex()


def turned_hashes(rgb: NDArray[np.uint8]) -> list[tuple[str, str]]:
    """`hashes` of the photo at its four quarter turns, upright first: a turned rescan still
    meets the stored (upright) hashes of the first copy, like the image vectors do."""
    return [hashes(np.ascontiguousarray(np.rot90(rgb, k))) for k in range(4)]


def distance(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()


class Others:
    """What a photo is compared with, read once: the hashes and `model`'s vectors of every photo
    and of every exported picture (`export_hashes`)."""

    # shortcut: `photo_analyse` keeps one for a slice, so with IMMASCAN_WORKERS > 1 it misses a scan
    # rendered meanwhile; look the last seconds up again if that ever shows

    def __init__(self, s: Session, model: str | None = embeddings.MODEL_ID) -> None:
        hashed: list[Any] = []
        vectors: list[Any] = []
        for t in (Photo, ExportHash):
            query = select(t.id, t.phash, t.dhash).where(t.phash.is_not(None))
            hashed += [(i, p, d, t is ExportHash) for i, p, d in s.execute(query) if p and d]
            if model:
                rows = s.execute(select(t.id, t.embedding).where(t.embedding_model == model))
                vectors += [
                    (i, np.frombuffer(v, np.float32), t is ExportHash) for i, v in rows if v
                ]
        self.model = model
        self.ids = np.array([h[0] for h in hashed], np.str_)
        pairs = [(int(h[1], 16), int(h[2], 16)) for h in hashed]
        self.hashes = np.array(pairs, np.uint64).reshape(-1, 2)
        self.exported = np.array([h[3] for h in hashed], np.bool_)
        self.vector_ids = np.array([v[0] for v in vectors], np.str_)
        self.vectors = np.stack([v[1] for v in vectors]) if vectors else None
        self.vector_exported = np.array([v[2] for v in vectors], np.bool_)

    def drop(self, photo_id: str) -> None:
        keep = self.ids != photo_id
        self.ids, self.hashes = self.ids[keep], self.hashes[keep]
        self.exported = self.exported[keep]
        keep = self.vector_ids != photo_id
        if self.vectors is not None and not keep.all():
            self.vectors, self.vector_ids = self.vectors[keep], self.vector_ids[keep]
            self.vector_exported = self.vector_exported[keep]

    def add(self, photo: Photo) -> None:
        """The photo has new hashes and a new vector: the next ones are compared with those."""
        assert photo.phash and photo.dhash
        self.drop(photo.id)
        self.ids = np.append(self.ids, photo.id)
        pair = np.array([[int(photo.phash, 16), int(photo.dhash, 16)]], np.uint64)
        self.hashes, self.exported = np.vstack([self.hashes, pair]), np.append(self.exported, False)
        if photo.embedding is not None and photo.embedding_model == self.model:
            vector = np.frombuffer(photo.embedding, np.float32)[None]
            self.vectors = vector if self.vectors is None else np.vstack([self.vectors, vector])
            self.vector_ids = np.append(self.vector_ids, photo.id)
            self.vector_exported = np.append(self.vector_exported, False)

    def closest(
        self,
        photo: Photo,
        turns: NDArray[np.float32] | None = None,
        hash_turns: list[tuple[str, str]] | None = None,
    ) -> tuple[str | None, str | None, str | None]:
        """`find_duplicate` against these."""
        assert photo.phash and photo.dhash
        exported = photo.status == "exported"
        by_hash = self._by_hash(photo.id, hash_turns or [(photo.phash, photo.dhash)], exported)
        if turns is None and photo.embedding is not None:
            turns = np.frombuffer(photo.embedding, np.float32)[None]
        by_vec = self._by_vector(photo.id, turns, exported)
        rank = {None: 0, "possible": 1, "duplicate": 2}
        stronger = by_vec if rank[by_vec[1]] > rank[by_hash[1]] else by_hash
        if by_hash[0] is not None and by_hash[0] == by_vec[0]:
            return *stronger, "both"
        if stronger[1] is None:
            return None, None, None
        return *stronger, "embedding" if stronger is by_vec else "hash"

    def _by_hash(
        self, photo_id: str, hash_turns: list[tuple[str, str]], exported: bool
    ) -> tuple[str | None, str | None]:
        keep = self.ids != photo_id
        if exported:
            keep &= ~self.exported
        ids = self.ids[keep]
        if not len(ids):
            return None, None
        turns = np.array([(int(p, 16), int(d, 16)) for p, d in hash_turns], np.uint64)
        apart = np.bitwise_count(self.hashes[keep] ^ turns[:, None]).astype(int)
        score = apart[..., 0] * 100 + apart[..., 1]  # the pHash first, then the dHash, then the id
        best = int(score.min())
        p, d = divmod(best, 100)
        if p > POSSIBLE:
            return None, None
        found = str(min(ids[(score == best).any(0)]))
        return found, "duplicate" if p <= DUPLICATE and d <= DHASH_AGREES else "possible"

    def _by_vector(
        self, photo_id: str, turns: NDArray[np.float32] | None, exported: bool
    ) -> tuple[str | None, str | None]:
        """(id, level) by cosine: the best of the photo's quarter turns against each stored
        (upright) vector, so a wrongly turned rescan still matches."""
        keep = self.vector_ids != photo_id
        if exported:
            keep &= ~self.vector_exported
        if turns is None or self.vectors is None or not keep.any():
            return None, None
        cos = (self.vectors[keep] @ turns.T).max(axis=1)
        k = int(cos.argmax())
        if cos[k] < embeddings.POSSIBLE:
            return None, None
        level = "duplicate" if cos[k] >= embeddings.DUPLICATE else "possible"
        return str(self.vector_ids[keep][k]), level


def find_duplicate(
    s: Session,
    photo: Photo,
    turns: NDArray[np.float32] | None = None,
    hash_turns: list[tuple[str, str]] | None = None,
) -> tuple[str | None, str | None, str | None]:
    """(id, level, reason) of the closest earlier picture: a photo still here or an exported
    one's hash row; level "duplicate", "possible" or None; reason "hash" (pHash/dHash at the
    photo's quarter turns from `turned_hashes`, or its stored upright ones), "embedding" (image
    vector, `turns` = the photo's quarter turns from embeddings.embed, or its stored vector) or
    "both" when they point at the same picture. The stronger level wins, the hash on a tie. Warn
    only. An exported photo is not checked against export hashes (its own is there)."""
    model = photo.embedding_model if turns is None else embeddings.MODEL_ID
    return Others(s, model).closest(photo, turns, hash_turns)


_STATS_LOCKS: dict[Path, threading.Lock] = {}  # one per master path (a few bytes each)
_STATS_LOCKS_GUARD = threading.Lock()


@lru_cache(maxsize=2)  # ~12 MB each: the photo being edited, and the one before it
def _stats_copy(path: Path, size: int, mtime_ns: int) -> NDArray[np.float32]:
    master = imaging.open_image(path)
    k = max(1, int((master.width * master.height / STATS_PIXELS) ** 0.5))
    rgb = np.asarray(to_unit(master.shrink(k, k)).numpy(), np.float32)
    rgb.flags.writeable = False  # shared between calls
    return rgb


def _measured(path: Path, size: int, mtime_ns: int) -> NDArray[np.float32]:
    with _STATS_LOCKS_GUARD:
        lock = _STATS_LOCKS.setdefault(path, threading.Lock())
    with lock:  # single flight: a burst of slider requests shrinks the master once
        return _stats_copy(path, size, mtime_ns)


def _measured_on(data: Path, photo: Photo) -> Path:
    """The file the colour is measured on and tried out on: the master; for a disc photo its
    preview (upright, sRGB), as that happens in requests and a progressive original is held whole
    while it is decoded, at any size."""
    if photo.original:
        return data / "photos" / photo.id / "preview.jpg"
    return data / photo.master_path


def stats_copy(data: Path, photo: Photo) -> NDArray[np.float32]:
    """The measuring copy of the master: a block-average shrink on a sequential read of its
    own (the cheapest in memory), kept per master file while it is unchanged (every Advanced
    slider move recomputes the parameters from it)."""
    path = _measured_on(data, photo)
    st = path.stat()
    return _measured(path, st.st_size, st.st_mtime_ns)


@lru_cache(maxsize=64)  # a few hundred bytes each: every look tried on the last photos
def _params(path: Path, size: int, mtime_ns: int, look: str) -> dict[str, Any]:
    adv, preset, keep_tone = json.loads(look)
    rgb = _measured(path, size, mtime_ns)
    return colour_params(rgb, AdvancedIn.model_validate(adv), preset, keep_tone)


def stats(data: Path, photo: Photo, colour: ColourIn | None = None) -> dict[str, Any]:
    """`colour_params` of the master for these settings (preset, tone, Advanced overrides), kept
    per master file and look: the fit takes ~0.6 s on x86 (more on a Pi) and the table, the
    preview, Advanced and the render all ask for the same look in turn (m25). Read only."""
    c = colour or ColourIn()
    path = _measured_on(data, photo)
    st = path.stat()
    look = json.dumps([c.advanced.model_dump(), c.preset, c.keep_tone])
    return _params(path, st.st_size, st.st_mtime_ns, look)


def global_colour(x: pyvips.Image, colour: ColourIn, params: dict[str, Any]) -> pyvips.Image:
    """The colour settings on float 0..1 RGB, 8-bit sRGB out: `apply_colour` blended with the
    original by the strength. The render and the browser's preview table both come from here."""
    if colour.enabled and colour.strength:
        out = apply_colour(x, params, colour.clahe, colour.advanced.clahe_clip or CLAHE_CLIP)
        s = colour.strength / 100
        img = (x * 255 * (1 - s) + out * s) if s < 1 else out
    else:
        img = x * 255
    return (img + 0.5).cast("uchar").copy(interpretation="srgb")


LUT_SIZE = 49  # entries a channel (353 KB): 33 misses the clamp knees by up to 5 levels, 49 by 3
LUT_FINE = 65  # (824 KB) where the steps bend hard (`lut_size`): a lift 49 misses by 3, 65 by 1


def lut_size(params: dict[str, Any]) -> int:
    """The finer table where the colour steps bend hardest: a midtone lift, a kept tone's gamut
    edge, a stretch of 2.5x or more (an underexposed print: 49 missed its clamp knee by 5, m25)."""
    if not params:
        return LUT_SIZE
    steep = max(1 / (np.array(params["hi"]) - np.array(params["lo"]))) >= 2.5
    return LUT_FINE if params["lift"] != 1 or params["keep"] or steep else LUT_SIZE


def colour_lut(colour: ColourIn, params: dict[str, Any], n: int = LUT_SIZE) -> NDArray[np.uint8]:
    """The global colour steps (levels, neutral balance, gamma, lightness and the a/b shift) as
    an n x n x n x 3 table: entry [r, g, b] is what the render makes of the input colour
    (r, g, b) / (n - 1). CLAHE is local, so it is left out (the render adds it)."""
    axis = np.linspace(0, 1, n, dtype=np.float32)
    grid = np.stack(np.meshgrid(axis, axis, axis, indexing="ij"), axis=-1).reshape(n * n, n, 3)
    flat = colour.model_copy(update={"clahe": False})
    img = global_colour(pyvips.Image.new_from_array(grid), flat, params)
    return np.asarray(img.numpy(), np.uint8).reshape(n, n, n, 3)


@lru_cache(maxsize=2)  # 6-12 MB each: the photo being edited, and the one before it
def _preview_master(path: Path, size: int, mtime_ns: int) -> pyvips.Image:
    from immascan_api import split  # split imports restore

    master = imaging.open_image(path)
    scale = min(1.0, split.PHOTO_PREVIEW_LONG_SIDE / max(master.width, master.height))
    return (master.resize(scale) if scale < 1 else master).copy_memory()


def colour_preview(data: Path, photo: Photo, colour: ColourIn) -> pyvips.Image:
    """Preview-size copy of the master with `colour` (including CLAHE and strength) and the
    photo's rotation applied, 8-bit sRGB. Dust is not applied. The preview-size master is kept
    per master file: decoding the whole master for every look cost ~0.3 s (m25)."""
    path = _measured_on(data, photo)
    st = path.stat()
    small = _preview_master(path, st.st_size, st.st_mtime_ns)
    params = stats(data, photo, colour) if colour.enabled and colour.strength else {}
    img = global_colour(to_unit(small), colour, params)
    return img.rot(f"d{photo.rotation}") if photo.rotation else img


def tone_value(tone: KeepTone) -> bool | None:
    """`ColourIn.keep_tone` a default of `tone` stores: "preset" leaves it to the preset."""
    return {"always": True, "never": False}.get(tone)


def auto_colour(rgb: NDArray[np.float32], tone: KeepTone = "preset") -> dict[str, Any]:
    """The colour settings automatic correction gives a print: the picked preset, applied
    (a toned print keeps its tone, unless the default `tone` says always or never), or off when
    nothing needs correcting; with the pick, so the UI can say why. The user can switch preset
    or turn it off."""
    pick = pick_preset(rgb)
    keep = tone_value(tone)
    return ColourOut(
        enabled=pick.preset is not None,
        preset=pick.preset or "faded",
        keep_tone=(True if pick.keep_tone else None) if keep is None else keep,
        pick=pick,
    ).model_dump()


def pick_colour(db: Session | None, data: Path, photo: Photo) -> dict[str, Any]:
    """The colour settings of a photo that has none stored yet."""
    tone = default_tone(db, photo.album_id) if db else "preset"
    return auto_colour(stats_copy(data, photo), tone)


def auto_colour_on(db: Session, scan: Scan) -> bool:
    """Whether photos cut from `scan` are corrected automatically: the scan's own choice, else
    the setting `auto_colour` (off by default: originals are kept as they are)."""
    if scan.auto_colour is not None:
        return scan.auto_colour
    row = db.get(Setting, "auto_colour")
    return bool(row and row.value)


def default_preset(db: Session, scan: Scan) -> DefaultPreset:
    """The preset new photos of `scan` start from: its album's, else the setting
    `colour_preset`; "auto" (the default) lets each photo's measurements pick."""
    album = db.get(Album, scan.album_id) if scan.album_id else None
    chosen: DefaultPreset | None = (album.presets or {}).get("colour_preset") if album else None
    if chosen:  # stored through AlbumPresets / AutoColourIn, so a valid name
        return chosen
    row = db.get(Setting, "colour_preset")
    return row.value if row else "auto"


def default_tone(db: Session, album_id: str | None) -> KeepTone:
    """Whether new photos keep their print's tone: the album's choice, else the setting
    `keep_tone`; "preset" (the default) leaves it to the preset and the automatic pick."""
    album = db.get(Album, album_id) if album_id else None
    chosen: KeepTone | None = (album.presets or {}).get("keep_tone") if album else None
    if chosen:
        return chosen
    row = db.get(Setting, "keep_tone")
    return row.value if row else "preset"


def with_tone[C: ColourIn](db: Session, photo: Photo, colour: C) -> C:
    """`colour` with an unset keep_tone filled from the default (album, then setting), so a
    preset switch in Review keeps the choice; an explicit true or false stays."""
    if colour.keep_tone is not None:
        return colour
    return colour.model_copy(update={"keep_tone": tone_value(default_tone(db, photo.album_id))})


def default_colour(db: Session, scan: Scan) -> dict[str, Any] | None:
    """Colour settings of a new photo, or None to let the first render pick a preset
    (`auto_colour`). Automatic correction on: a fixed default preset is applied as it is;
    off: nothing is applied, the photo only starts from that preset if the user turns it on."""
    preset = default_preset(db, scan)
    keep = tone_value(default_tone(db, scan.album_id))
    if auto_colour_on(db, scan):
        return None if preset == "auto" else ColourOut(preset=preset, keep_tone=keep).model_dump()
    off = ColourOut(enabled=False, preset="faded" if preset == "auto" else preset, keep_tone=keep)
    return off.model_dump()


def default_dust(db: Session) -> dict[str, Any] | None:
    """Dust settings of a newly cut photo: with the setting `auto_dust` on (off by default),
    removal is on and the detected mask applied without a look first; the user can edit the
    mask or turn it off per photo. None: off, as before (FR-14 opt-in)."""
    row = db.get(Setting, "auto_dust")
    return DustOut(enabled=True, approved=True).model_dump() if row and row.value else None


def untouched(photo: Photo) -> bool:
    """A disc photo (m36) as it came: no colour step and no dust mask applies, so it is shown and
    exported from its original and has no render. A turn by the user does not count."""
    if photo.original is None or not photo.colour:
        return False
    colour = ColourOut.model_validate(photo.colour)
    dust = DustOut.model_validate(photo.dust or {})
    return not (colour.enabled and colour.strength) and not (dust.enabled and dust.approved)


def process(data: Path, photo: Photo) -> pyvips.Image:
    """The master with the photo's settings applied: full resolution, 8-bit sRGB, rotated."""
    master = imaging.open_master(data / photo.master_path, access="random")
    x = to_unit(master)
    if photo.colour:
        colour = ColourOut.model_validate(photo.colour)
    else:  # not decided yet (first render pending): the same rule the render job applies
        colour = ColourOut.model_validate(pick_colour(object_session(photo), data, photo))
    params = stats(data, photo, colour) if colour.enabled and colour.strength else {}
    if lowmem.active():
        _stats_copy.cache_clear()  # up to 48 MB: a progressive JPEG is held whole from here on
    img = global_colour(x, colour, params)
    dust = DustOut.model_validate(photo.dust or {})
    if dust.enabled and dust.approved and (path := mask_path(data, photo)).is_file():
        mask = pyvips.Image.new_from_file(str(path)).extract_band(0).numpy()
        # one writable uint8 copy of the photo (~100 MB at 35 Mpx: a photo, not a page), filled
        # in place and handed back without a second copy
        rgb = inpaint(_pixels(img), mask, dust.method)
        img = pyvips.Image.new_from_memory(rgb.data, img.width, img.height, 3, "uchar")
        img = img.copy(interpretation="srgb")
    if photo.rotation:
        img = img.rot(f"d{photo.rotation}")
    return img


def _inputs(data: Path, photo: Photo) -> tuple[Any, ...]:
    mask = mask_path(data, photo)
    edited = mask.stat().st_mtime_ns if mask.is_file() else None
    return photo.master_path, photo.rect, photo.rotation, photo.colour, photo.dust, edited


def version_key(data: Path, photo: Photo) -> str:
    """Hash of everything that decides the render's pixels, reduced to what has an effect (colour
    off at any strength is one key; the CLAHE limit only counts with CLAHE on; dust only when an
    approved mask is applied). The master's size and mtime stand for its pixels: a re-cut
    rewrites it under the same path. Raises OSError without a master."""
    st = (data / photo.master_path).stat()
    colour: Any = photo.colour
    if colour is not None:
        c = ColourOut.model_validate(colour)
        colour = c.model_dump(exclude={"pick"}) if c.enabled and c.strength else "off"
        if colour != "off" and not c.clahe:
            colour["advanced"]["clahe_clip"] = None
        if colour != "off":  # fields m20 added, left at their default, as before: old keys hold
            for drop, default in (("preset", "faded"), ("keep_tone", None)):
                if colour[drop] == default:
                    del colour[drop]
            if colour["advanced"]["lift"] is None:
                del colour["advanced"]["lift"]
            keep = PRESETS[c.preset].keep_tone if c.keep_tone is None else c.keep_tone
            if c.preset in ("cast", "dark") or keep:  # m25 changed their pixels: not the old files
                colour["m25"] = True
    dust = DustOut.model_validate(photo.dust or {})
    mask = mask_path(data, photo)
    applied = None
    if dust.enabled and dust.approved and mask.is_file():
        # the same settings fill large defects otherwise without the MI-GAN weights. Not whether
        # low-memory mode is on: that would render every such photo again, with the simpler fill
        learned = dust.method == "auto" and _migan_there()
        applied = [hashlib.sha256(mask.read_bytes()).hexdigest(), dust.method, learned]
    raw = [PIPELINE, photo.master_path, st.st_size, st.st_mtime_ns, photo.rotation, colour, applied]
    return hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()[:32]


def versions_dir(data: Path, photo_id: str) -> Path:
    return data / "photos" / photo_id / "versions"


def enqueue_render(s: Session, photo: Photo) -> None:
    """The settings changed: point the photo at the render version of the new settings when one
    is cached (shown at once), else drop the render (render() then builds the image on request);
    either way queue a render job unless one is waiting. On a hit, and for an untouched disc photo
    (it has no render), the job only refreshes the hashes, vector and duplicate (a rotation
    changes them), without rendering."""
    data = Settings.from_env().data
    rel = None
    try:
        path = versions_dir(data, photo.id) / f"{version_key(data, photo)}.jpg"
        if path.is_file() and not untouched(photo):
            os.utime(path)  # the newest: the per-photo cap keeps it
            rel = str(path.relative_to(data))
    except OSError:  # no master yet, or a version pruned just now: render it
        rel = None
    photo.render_path = rel
    # an explicit UPDATE: if a render job committed a path since this row was loaded, the attribute
    # assignment above is no change and would leave that stale render in place
    s.execute(update(Photo).where(Photo.id == photo.id).values(render_path=rel))
    if rel and not (data / rel).is_file():  # pruned while the UPDATE waited for the write lock
        photo.render_path = rel = None
        s.execute(update(Photo).where(Photo.id == photo.id).values(render_path=None))
    jobs.enqueue_once(s, "photo_render", photo.id)


def _mtime(f: Path) -> int | None:
    try:
        return f.stat().st_mtime_ns
    except FileNotFoundError:  # removed meanwhile (another prune, a re-cut, cleanup)
        return None


def prune_folder(data: Path, photo_id: str, current: str | None, keep: int) -> None:
    """Delete all but the newest `keep` versions of the photo (by mtime), never `current` (its
    render_path), plus run leftovers older than an hour and a pre-m13 render.jpg."""
    folder = versions_dir(data, photo_id)
    keep_path = data / current if current else None
    stamped = [(m, f) for f in folder.glob("*.jpg") if (m := _mtime(f)) is not None]
    files = [f for _, f in sorted(stamped, reverse=True)]
    old = [f for f in files[keep:] if f != keep_path]
    now = time.time_ns()
    old += [f for f in folder.glob("*.part") if now - (_mtime(f) or now) > 3600 * 10**9]
    legacy = data / "photos" / photo_id / "render.jpg"
    if legacy != keep_path:
        old.append(legacy)
    for f in old:
        f.unlink(missing_ok=True)


def prune(s: Session, data: Path, photo_id: str, keep: int) -> None:
    """`prune_folder` under the write lock, with render_path read fresh inside it: render jobs
    and PATCHes change render_path only while holding that lock, so the file the row points at
    is never the one deleted. Commits (releases the lock)."""
    held = s.execute(update(Photo).where(Photo.id == photo_id).values(id=photo_id))
    current = s.scalar(select(Photo.render_path).where(Photo.id == photo_id))
    try:
        if held.rowcount:  # type: ignore[attr-defined]
            prune_folder(data, photo_id, current, keep)
    finally:
        s.commit()


def prune_versions(data: Path, days: int, now: datetime | None = None) -> None:
    """Retention (daily): photos that are ready or exported and unchanged for `days` keep only
    their current render. `updated_at` also moves on metadata edits, so the clock restarts then.
    One photo's failure is logged and the rest go on."""
    cutoff = ((now or datetime.now(UTC)) - timedelta(days=days)).isoformat()
    engine = make_engine(data / "immascan.db")
    try:
        with Session(engine) as s:
            done = select(Photo.id).where(
                Photo.status.in_(("ready", "exported")), Photo.updated_at < cutoff
            )
            for photo_id in list(s.scalars(done)):
                if not (
                    versions_dir(data, photo_id).is_dir()
                    or (data / "photos" / photo_id / "render.jpg").is_file()
                ):
                    continue  # nothing to delete (disc photos): no write per photo and day
                try:
                    prune(s, data, photo_id, 0)
                except OSError, SQLAlchemyError:
                    s.rollback()
                    log.exception("pruning the render versions of %s failed", photo_id)
    finally:
        engine.dispose()


def queue_missing_renders(engine: Engine) -> None:
    """At start (after crashed jobs are re-queued): photos still in review or ready without a
    render (cut before renders existed), with a render of other pixels than their settings now
    give (a release changed a look, m25: Strong colour cast, Dark, kept tones; or the master was
    re-tiled), or without a vector of the current embedding model (rendered before it, or by
    another one) while it is available, get one queued. Not those with a render waiting or
    running, nor those whose last render failed (the Jobs view retries it), nor exported ones.
    Disc photos (thousands at once) never get a job each: one `photo_analyse` sees to them."""
    from immascan_api import analyse  # analyse builds on this module

    with Session(engine) as s, s.begin():
        last: dict[str, str] = {}  # photo id -> status of its newest render job
        for pid, status in s.execute(
            select(Job.payload["photo_id"].as_string(), Job.status)
            .where(Job.kind == "photo_render")
            .order_by(Job.id)
        ):
            last[pid] = status
        stale: list[Any] = [Photo.render_path.is_(None)]
        if embeddings.available():
            stale.append(Photo.embedding_model.is_distinct_from(embeddings.MODEL_ID))
        live = Photo.status.in_(("review", "ready"))
        disc = select(PhotoOriginal.photo_id)
        todo = set(s.scalars(select(Photo.id).where(or_(*stale), live, Photo.id.not_in(disc))))
        # disc photos without a render: only those that `untouched` says need one, and not those
        # with no colour yet (their analysis is still to come)
        colour, dust = Photo.colour, Photo.dust
        corrected = and_(
            colour["enabled"].as_boolean().is_(True),
            colour["strength"].as_integer().is_distinct_from(0),
        )
        cleaned = and_(
            dust["enabled"].as_boolean().is_(True), dust["approved"].as_boolean().is_(True)
        )
        lost = select(Photo.id).where(live, Photo.render_path.is_(None), Photo.id.in_(disc))
        todo |= set(s.scalars(lost.where(or_(corrected, cleaned))))
        if embeddings.available():
            todo |= set(s.scalars(select(Photo.id).where(stale[1], live, Photo.id.in_(disc))))
        data = Settings.from_env().data
        for photo in s.scalars(select(Photo).where(live, Photo.render_path.is_not(None))):
            try:
                if Path(photo.render_path or "").stem != version_key(data, photo):
                    todo.add(photo.id)
            except OSError:  # no master (cleaned up): nothing to render from
                pass
            except ValueError as e:  # a stored setting that fails to validate: start anyway
                log.warning("render key of photo %s: %s", photo.id, type(e).__name__)
        # running: a worker container may hold it while the API restarts
        held = (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.FAILED)
        todo = {pid for pid in todo if last.get(pid) not in held}
        for pid in sorted(todo.difference(s.scalars(disc))):
            s.add(Job(kind="photo_render", payload={"photo_id": pid}))
        analyse.again(s, todo)


def queue_retile(engine: Engine) -> None:
    """At start, until it has run once: one job that re-tiles the masters cut before v0.8.0 (a
    data dir without photos has none, so it is marked done at once)."""
    with Session(engine) as s, s.begin():
        if s.get(Setting, "masters_tiled") is not None:
            return
        if s.scalar(select(Photo.id).limit(1)) is None:
            s.add(Setting(key="masters_tiled", value=True))
            return
        waiting = select(Job.id).where(
            Job.kind == "masters_retile", Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING))
        )
        if s.scalar(waiting) is None:
            s.add(Job(kind="masters_retile", payload={}))


def retile_master(s: Session, data: Path, photo_id: str) -> bool:
    """Rewrite one photo's master as a tiled TIFF, same pixels, if it is a strip TIFF (cut
    before v0.8.0: rendering it rotated decodes the whole photo into memory, ~3x a tiled one's).
    Under the write lock, only if the file is unchanged and no split or crop of its scan is
    waiting or running (a re-cut replaces masters after its commit). A render that is current
    moves to the new master's key (its size and mtime are in it): the pixels are the same, so
    nothing is rendered again. True if rewritten."""
    photo = s.get(Photo, photo_id)
    if photo is None or not photo.master_path or photo.original:  # an original is never rewritten
        return False
    path = data / photo.master_path
    try:
        st = path.stat()
        img = pyvips.Image.new_from_file(str(path), access="sequential")
        if img.get("vips-loader") != "tiffload" or "tile-width" in img.get_fields():
            return False
    except OSError, pyvips.Error:
        return False
    tmp = path.with_name(f"master.{new_id()}.part")
    try:
        img.tiffsave(str(tmp), compression="deflate", predictor="horizontal", tile=True)
        held = s.execute(update(Photo).where(Photo.id == photo_id).values(id=photo_id))  # lock
        if not held.rowcount:  # type: ignore[attr-defined]
            s.rollback()  # deleted meanwhile
            return False
        s.refresh(photo)
        busy = select(Job.id).where(
            Job.kind.in_(("scan_split", "scan_crop")),
            Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING)),
            Job.payload["scan_id"].as_string() == photo.scan_id,
        )
        now = path.stat()
        if s.scalar(busy) is not None or (now.st_size, now.st_mtime_ns) != (
            st.st_size,
            st.st_mtime_ns,
        ):
            s.rollback()
            return False
        render = data / photo.render_path if photo.render_path else None
        current = render is not None and render.stem == version_key(data, photo)
        os.replace(tmp, path)
        if render is not None and current:
            moved = versions_dir(data, photo.id) / f"{version_key(data, photo)}.jpg"
            os.replace(render, moved)
            photo.render_path = str(moved.relative_to(data))
        s.commit()
        return True
    # unreadable pixels or a bad stored setting: left as they are, the job goes on
    except OSError, pyvips.Error, ValueError:
        s.rollback()
        return False
    finally:
        tmp.unlink(missing_ok=True)


def masters_retile(payload: dict[str, Any]) -> None:
    """Job: `retile_master` for every photo that can still be rendered (review, ready), then mark
    it done so it never runs again (every master cut since v0.8.0 is tiled). The current render
    moves to the new key; older versions are rendered again when asked for."""
    data = Settings.from_env().data
    engine = make_engine(data / "immascan.db")
    try:
        for part in (data / "photos").glob("*/master.*.part"):  # a crashed run's leftovers
            part.unlink(missing_ok=True)
        with Session(engine) as s:
            todo = list(s.scalars(select(Photo.id).where(Photo.status.in_(("review", "ready")))))
            done = 0
            for n, pid in enumerate(todo, 1):
                done += retile_master(s, data, pid)
                jobs.report(payload, n / len(todo))  # after its commit or rollback
            log.info("re-tiled %d masters cut before v0.8.0", done)
            s.merge(Setting(key="masters_tiled", value=True))
            s.commit()
    finally:
        engine.dispose()


jobs.HANDLERS["masters_retile"] = masters_retile


@dataclass
class Look:
    """What `make_look` made of a photo's settings, for `keep_look`."""

    inputs: tuple[Any, ...]  # what it was made from
    colour: dict[str, Any] | None
    turns: NDArray[np.float32] | None  # the vectors at its quarter turns
    hash_turns: list[tuple[str, str]]
    made: Path | None  # the file with the picture (None: an untouched disc photo has none) ...
    final: Path | None  # ... and its place; the same path when it was there already


def preview_small(data: Path, photo: Photo) -> pyvips.Image:
    """An untouched disc photo as shown, at the size for hashes and vector. From its preview: its
    own file, also a tagged copy of it, may only be opened by `imaging.open_master`."""
    img = pyvips.Image.thumbnail(str(data / "photos" / photo.id / "preview.jpg"), HASH_SIDE)
    return img.rot(f"d{photo.rotation}") if photo.rotation else img


def make_look(data: Path, photo: Photo) -> Look:
    """Write the render version of the photo's settings (or find it) and take its hashes and
    vector; of an untouched disc photo, take them from its preview. Changes no row."""
    seen = _inputs(data, photo)
    made = final = None
    if untouched(photo):
        img = preview_small(data, photo)
    else:
        folder = versions_dir(data, photo.id)
        folder.mkdir(parents=True, exist_ok=True)
        made = final = folder / f"{version_key(data, photo)}.jpg"
        if not final.is_file():  # else cached: only the hashes and the vector are redone
            made = folder / f"{final.stem}.{new_id()}.part"  # a name of this run's own
            process(data, photo).jpegsave(str(made), Q=RENDER_Q)
        if lowmem.active():
            _stats_copy.cache_clear()  # up to 48 MB, before the vector's model comes in
        img = pyvips.Image.thumbnail(str(made), HASH_SIDE)
    small = np.ascontiguousarray(img.numpy()[..., :3])
    return Look(seen, photo.colour, embeddings.embed(small), turned_hashes(small), made, final)


def keep_look(
    s: Session, data: Path, photo: Photo, look: Look, others: Others | None = None
) -> bool:
    """Put `look` on the photo, under the write lock; the caller commits. False (rolled back, its
    file gone) when the photo was changed or deleted meanwhile."""
    # take the write lock first, then look again: a PATCH that drops the render cannot
    # land between the check and the commit (it waits for this one)
    [pid] = inspect(photo).identity or ()  # `photo.id` asks for the row, which may be gone
    held = s.execute(update(Photo).where(Photo.id == pid).values(id=pid))
    if not held.rowcount:  # type: ignore[attr-defined]
        # cleaned up (or re-split away) meanwhile: what this run wrote goes too
        s.rollback()
        shutil.rmtree(data / "photos" / pid, ignore_errors=True)
        return False
    s.refresh(photo)
    if photo.colour is None:  # `photo_analyse` leaves its pick to this commit
        photo.colour = look.colour
    if _inputs(data, photo) != look.inputs:  # changed meanwhile: the job queued then redoes it
        s.rollback()
        if look.made and look.made != look.final:
            look.made.unlink(missing_ok=True)  # a re-cut may have removed the folder
        return False
    if look.made is None or look.final is None:
        photo.render_path = None
    else:
        if look.made != look.final:
            os.replace(look.made, look.final)
        else:
            os.utime(look.final)
        photo.render_path = str(look.final.relative_to(data))
    photo.phash, photo.dhash = look.hash_turns[0]
    photo.embedding = None if look.turns is None else look.turns[0].tobytes()
    photo.embedding_model = None if look.turns is None else embeddings.MODEL_ID
    photo.duplicate_of, photo.duplicate_level, photo.duplicate_reason = (
        others.closest(photo, look.turns, look.hash_turns)
        if others
        else find_duplicate(s, photo, look.turns, look.hash_turns)
    )
    return True


def photo_render(payload: dict[str, Any]) -> None:
    """Job: write the render version of the current settings (or reuse it) and its hashes."""
    data = Settings.from_env().data
    engine = make_engine(data / "immascan.db")
    try:
        with Session(engine) as s:
            if (photo := s.get(Photo, payload["photo_id"])) is None:
                return  # deleted (or re-split away) meanwhile
            if photo.colour is None:  # first render: decide the default once, the UI shows it
                default = auto_colour(stats_copy(data, photo), default_tone(s, photo.album_id))
                # unless the user set colour meanwhile: the condition keeps their choice
                s.execute(
                    update(Photo)
                    .where(Photo.id == photo.id, Photo.colour.is_(None))
                    .values(colour=default)
                )
                s.commit()
                s.refresh(photo)
            if not keep_look(s, data, photo, make_look(data, photo)):
                return
            s.commit()
            try:  # the render is saved: a failed clean-up must not fail the job
                prune(s, data, photo.id, VERSIONS_PER_PHOTO)
            except OSError, SQLAlchemyError:
                s.rollback()
                log.exception("pruning the render versions of %s failed", photo.id)
    finally:
        engine.dispose()


jobs.HANDLERS["photo_render"] = photo_render


def set_dust(photo: Photo, **change: Any) -> None:
    photo.dust = DustOut.model_validate(photo.dust or {}).model_dump() | change  # new dict: saved


def enqueue_dust(s: Session, photo: Photo) -> None:
    jobs.enqueue_once(s, "photo_dust", photo.id)


def photo_dust(payload: dict[str, Any]) -> None:
    """Job: detect dust on the master at mask size and save dustmask.png (upright, before the
    photo's rotation, as `process` applies it). In low-memory mode a disc photo's preview stands
    for its master: a progressive JPEG takes 72 MB to decode at any size."""
    data = Settings.from_env().data
    engine = make_engine(data / "immascan.db")
    try:
        with Session(engine) as s:
            if (photo := s.get(Photo, payload["photo_id"])) is None:
                return
            rect = photo.rect
            side = MASK_LEAN_SIDE if lowmem.active() else MASK_LONG_SIDE
            source = data / photo.master_path
            if lowmem.active():
                source = _measured_on(data, photo)
            master = imaging.open_master(source, long_side=side)
            scale = min(1.0, side / max(master.width, master.height))
            small = (to_unit(master.resize(scale)) * 255 + 0.5).cast("uchar")
            mask = detect_dust(np.ascontiguousarray(small.numpy()))
            path = mask_path(data, photo)
            tmp = path.with_suffix(".tmp.png")
            pyvips.Image.new_from_array(mask).pngsave(str(tmp))
            s.refresh(photo)
            if photo.rect != rect:  # re-cut meanwhile: this mask is of the old master
                tmp.unlink()
                return
            os.replace(tmp, path)
            set_dust(photo, mask=True)
            if DustOut.model_validate(photo.dust).approved:  # a re-detection under an approval
                enqueue_render(s, photo)
            s.commit()
    finally:
        engine.dispose()


jobs.HANDLERS["photo_dust"] = photo_dust

settings_router = APIRouter(
    prefix="/api/settings", tags=["restore"], dependencies=[Depends(require_session)]
)


class AutoColourIn(BaseModel):
    """Sent whole: `preset` left out is "auto"."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool
    preset: DefaultPreset = "auto"  # the default preset (an album's comes first)
    keep_tone: KeepTone | None = None  # whether new photos keep their print's tone; None: as stored


@settings_router.get("/auto_colour")
def get_auto_colour(db: Db) -> AutoColourIn:
    row, preset = db.get(Setting, "auto_colour"), db.get(Setting, "colour_preset")
    return AutoColourIn(
        enabled=bool(row and row.value),
        preset=preset.value if preset else "auto",
        keep_tone=default_tone(db, None),
    )


@settings_router.put("/auto_colour")
def put_auto_colour(body: AutoColourIn, db: Db) -> AutoColourIn:
    """Restore photos automatically, and the preset they start from: for photos cut after the
    change (a scan can override the switch, an album the preset)."""
    db.merge(Setting(key="auto_colour", value=body.enabled))
    db.merge(Setting(key="colour_preset", value=body.preset))
    if body.keep_tone is not None:  # an older client leaves it out: the stored one stays
        db.merge(Setting(key="keep_tone", value=body.keep_tone))
    db.commit()
    return body.model_copy(update={"keep_tone": default_tone(db, None)})


class AutoDustIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


@settings_router.get("/auto_dust")
def get_auto_dust(db: Db) -> AutoDustIn:
    row = db.get(Setting, "auto_dust")
    return AutoDustIn(enabled=bool(row and row.value))


@settings_router.put("/auto_dust")
def put_auto_dust(body: AutoDustIn, db: Db) -> AutoDustIn:
    """Remove dust automatically: for photos cut after the change."""
    db.merge(Setting(key="auto_dust", value=body.enabled))
    db.commit()
    return body


class RenderVersionsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    days: Annotated[int, Field(ge=0, le=365)]


def version_days(db: Session) -> int:
    row = db.get(Setting, "render_versions_days")
    return VERSION_DAYS if row is None else int(row.value)


@settings_router.get("/render_versions")
def get_render_versions(db: Db) -> RenderVersionsIn:
    return RenderVersionsIn(days=version_days(db))


@settings_router.put("/render_versions")
def put_render_versions(body: RenderVersionsIn, db: Db) -> RenderVersionsIn:
    """How long a finished photo keeps its earlier render versions (dropped by the daily run)."""
    db.merge(Setting(key="render_versions_days", value=body.days))
    db.commit()
    return body


router = APIRouter(prefix="/api/photos", tags=["restore"], dependencies=[Depends(require_session)])
MAX_MASK_BYTES = 8 * 1024 * 1024  # a 3000 px PNG mask is far smaller


def _mask_of(db: Session, photo_id: str) -> tuple[Photo, Path]:
    if (photo := db.get(Photo, photo_id)) is None:
        raise HTTPException(404, "photo_not_found")
    photo_meta.no_video(photo)
    path = mask_path(Settings.from_env().data, photo)
    if not DustOut.model_validate(photo.dust or {}).mask or not path.is_file():
        raise HTTPException(404, "dustmask_not_found")
    return photo, path


class ColourAuto(BaseModel):
    """What the automatic colour steps compute for one photo and preset, in the units of
    `AdvancedIn`: the preset's starting values for the Advanced controls."""

    black_pct: float
    white_pct: float
    balance: int  # 100: the paper-border white lift in full (0 when the tone is kept)
    paper: bool  # a paper border was found (without one the balance does nothing)
    gamma: list[float]  # r, g, b
    l_black: float
    l_white: float
    clahe_clip: float
    lift: float  # 1: no midtone lift
    fade: float


def describe_auto(params: dict[str, Any], colour: ColourIn | None = None) -> ColourAuto:
    c = colour or ColourIn()
    spec = PRESETS[c.preset]
    keep = spec.keep_tone if c.keep_tone is None else c.keep_tone
    l_black, l_white = params["l"]
    return ColourAuto(
        black_pct=spec.pct[0],
        white_pct=spec.pct[1],
        balance=0 if keep else 100,
        paper=bool(max(params["gain"]) > 1),
        gamma=[float(g) for g in params["gamma"]],
        l_black=float(l_black),
        l_white=float(l_white),
        clahe_clip=CLAHE_CLIP,
        lift=float(params["lift"]),
        fade=float(params["fade"]),
    )


@router.get("/{photo_id}/colour/auto", dependencies=[Depends(with_room)])
def colour_auto(
    photo_id: str, db: Db, preset: Preset = "faded", keep_tone: bool | None = None
) -> ColourAuto:
    """The automatic values of the colour steps for this photo and preset (the Advanced panel's
    defaults), computed from its master with no overrides."""
    if (photo := db.get(Photo, photo_id)) is None or not photo.master_path:
        raise HTTPException(404, "photo_not_found")
    colour = with_tone(db, photo, ColourIn(preset=preset, keep_tone=keep_tone))
    return describe_auto(stats(Settings.from_env().data, photo, colour), colour)


ALIKE_LEVELS = 3  # two presets look alike when 99 % of the pixels differ by at most this (8-bit)
ALIKE_PIXELS = 150_000  # ... on a copy this size, fitted on its own (a seventh of the cost)


def alike_presets(db: Session, data: Path, photo: Photo) -> dict[str, list[str]]:
    """For each preset, the others that look the same on this photo: each fitted and applied as
    a tap in Review applies it (no overrides, the default tone) on a ~150 kpx copy of the
    measuring copy, compared per pixel. Five fits on the full measuring copy would take ~3 s
    (x86) before the first answer; the small copy moves the end points by under a level."""
    rgb = stats_copy(data, photo)
    k = max(1, round((rgb.shape[0] * rgb.shape[1] / ALIKE_PIXELS) ** 0.5))
    small = np.ascontiguousarray(rgb[::k, ::k])
    img = pyvips.Image.new_from_array(small)
    looks = {}
    for preset in PRESETS:
        c = with_tone(db, photo, ColourIn(preset=preset))  # type: ignore[arg-type]
        params = colour_params(small, c.advanced, c.preset, c.keep_tone)
        looks[preset] = global_colour(img, c, params).numpy().astype(np.int16)

    same: dict[str, list[str]] = {p: [] for p in looks}
    for i, p in enumerate(looks):
        for q in list(looks)[i + 1 :]:
            if (np.abs(looks[p] - looks[q]).max(2) > ALIKE_LEVELS).mean() <= 0.01:
                same[p].append(q)
                same[q].append(p)
    return same


class PresetsOut(BaseModel):
    alike: dict[str, list[str]]  # preset -> the presets that look the same on this photo


@router.get("/{photo_id}/colour/presets", dependencies=[Depends(with_room)])
def colour_presets(photo_id: str, db: Db) -> PresetsOut:
    """Which presets look alike on this photo (the strip says "same as ...")."""
    data = Settings.from_env().data
    if (
        (photo := db.get(Photo, photo_id)) is None
        or not photo.master_path
        or not (data / photo.master_path).is_file()
    ):
        raise HTTPException(404, "photo_not_found")
    return PresetsOut(alike=alike_presets(db, data, photo))


@router.post("/{photo_id}/colour/lut", dependencies=[Depends(with_room)])
def colour_lut_of(photo_id: str, body: ColourOut, db: Db) -> Response:
    """The table of `colour_lut` for these (unsaved) settings, as raw RGB bytes (r slowest, then
    g, then b; `X-Lut-Size` entries a channel): the browser maps the screen preview through it
    while a slider moves. Changes nothing (POST because the settings are a body)."""
    if (photo := db.get(Photo, photo_id)) is None or not photo.master_path:
        raise HTTPException(404, "photo_not_found")
    body = with_tone(db, photo, body)
    params = stats(Settings.from_env().data, photo, body) if body.enabled else {}
    n = lut_size(params)
    table = colour_lut(body, params, n)
    return Response(
        table.tobytes(),
        media_type="application/octet-stream",
        headers={"X-Lut-Size": str(n), "Cache-Control": "no-store"},
    )


@router.post("/{photo_id}/colour/preview", dependencies=[Depends(with_room)])
def colour_preview_of(photo_id: str, body: ColourOut, db: Db) -> Response:
    """Preview-size JPEG of the photo with these (unsaved) colour settings applied, including
    local contrast (CLAHE), strength and the photo's rotation; dust is not applied. Changes
    nothing (POST because the settings are a body)."""
    data = Settings.from_env().data
    if (
        (photo := db.get(Photo, photo_id)) is None
        or not photo.master_path
        or not (data / photo.master_path).is_file()
    ):
        raise HTTPException(404, "photo_not_found")
    body = with_tone(db, photo, body)
    img = colour_preview(data, photo, body)
    return Response(
        img.jpegsave_buffer(Q=90),
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/{photo_id}/dustmask")
def get_dustmask(photo_id: str, db: Db) -> Response:
    """The dust mask as shown with the photo (rotation applied): grey PNG, 255 = defect."""
    photo, path = _mask_of(db, photo_id)
    mask = pyvips.Image.new_from_file(str(path))
    mask = mask.rot(f"d{photo.rotation}") if photo.rotation else mask
    return Response(
        mask.pngsave_buffer(), media_type="image/png", headers={"Cache-Control": "no-cache"}
    )


@router.put("/{photo_id}/dustmask", status_code=204)
async def put_dustmask(photo_id: str, request: Request, db: Db) -> None:
    """The user's edited mask (PNG as shown, same size as GET's); approves it and re-renders."""
    photo, path = _mask_of(db, photo_id)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_MASK_BYTES:
            raise HTTPException(413, "dustmask_too_large")
    if not body.startswith(b"\x89PNG\r\n\x1a\n"):  # only the PNG parser runs on it
        raise HTTPException(422, "dustmask_invalid")
    stored = pyvips.Image.new_from_file(str(path))
    turned = photo.rotation in (90, 270)
    want = (stored.height, stored.width) if turned else (stored.width, stored.height)
    try:
        mask = pyvips.Image.new_from_buffer(bytes(body), "")
        if (mask.width, mask.height) != want:
            raise HTTPException(422, "dustmask_size")
        mask = (mask.extract_band(0) > 127).ifthenelse(255, 0).cast("uchar")
        if photo.rotation:
            mask = mask.rot(f"d{360 - photo.rotation}")
        tmp = path.with_suffix(".tmp.png")
        mask.pngsave(str(tmp))
    except pyvips.Error as e:
        raise HTTPException(422, "dustmask_invalid") from e
    os.replace(tmp, path)
    set_dust(photo, enabled=True, approved=True)
    enqueue_render(db, photo)
    db.commit()
