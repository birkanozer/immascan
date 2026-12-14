# m20-restore-presets — restoration presets from real scans (v1.8.0)

Source of truth for scope: BACKLOG `m20-restore-presets` (t00–t03).

## Today
`apps/api/src/immascan_api/restore.py`: one colour algorithm (fade correction): `colour_params`
measures (levels, neutral balance via `_neutral_mask`/`_cast`, per-channel gamma, LAB lightness,
optional CLAHE), `AdvancedIn` lets the user override each step, `colour_lut` gives the browser an
instant-preview LUT for the global steps, results go to the render cache. `auto_colour_on` /
`default_colour` decide whether auto correction applies (global setting, per-scan and per-album
override; default off). Sepia and B&W prints are detected as "not faded" and left alone.

## Decisions (user, 2026-12-14)
- Auto correction OFF: nothing is suggested or applied. ON: the app suggests a preset automatically
  per photo and applies it (user confirmed 2026-12-14); the result can be checked against the
  original with the before/after view, and the user can switch preset; HOW it picks (the measurements and thresholds) is documented clearly in the README.
- "Keep tone" is an option on every preset, not only sepia.
- Work from real scans: openly licensed raw, uncorrected scans of old prints from the internet.

## Shape
- t00 test material: public-domain / CC raw scans (Library of Congress, Wikimedia Commons, Flickr
  Commons, national archives) covering faded colour, B&W, sepia, strong cast, dark; ~10 per type.
  Images live outside git (e.g. /data/immascan-probe/restore-set/), only a manifest
  (URL, licence or rights statement per image — "no known restrictions" is not a licence —, type,
  why chosen) and the numbers are committed under `reports/<STAMP>_restore-presets/`.
  No ground truth exists for real prints: measure no-reference numbers (cast in LAB a*/b* of
  near-neutral areas, clipping, contrast/dynamic range, tone hue for sepia) before/after, and make
  contact sheets (thumbnails, original vs each preset) for the user to judge by eye. Contact sheets
  stay OUTSIDE git (real faces): sent to the user as files, never in reports/ or docs/. Synthetic
  aged prints (existing generator) stay for exact before/after numbers.
- Presets = starting values for the same Advanced controls plus the detection rule: Faded colour
  (today), Black and white (neutral grey, levels, cast removal), Sepia (restore contrast),
  Strong colour cast, Dark/underexposed; "keep tone" toggle on each (sepia-to-neutral = Sepia with
  keep tone off). Presets work with the instant-preview LUT and the render cache; per-album and
  global default preset (album presets already exist).
- Auto pick: a small, explainable classifier on measured stats (saturation, hue spread, cast
  strength, luminance) → preset; record the reason so the UI can show "chosen because …".

## Done when
- Numbers in the report, contact sheets sent to the user (outside git); the user picks/approves the presets' look before the
  release (milestone-end review).
- Tests per preset on synthetic prints (cast removed within ΔE target, tone kept when asked);
  README section "How automatic restoration chooses a preset"; CHANGELOG; BACKLOG m20 removed.
