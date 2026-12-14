# Restoration presets (m20 t00): real test prints and baseline numbers

51 real scans of old prints, measured before and after today's colour restoration (the one "faded colour"
algorithm in `apps/api/src/immascan_api/restore.py`). A real print has no ground truth, so the numbers are
no-reference measurements, and the user judges the look on contact sheets. They are the baseline for t01.

## The set
| Type | n | What it is |
|---|---|---|
| faded_colour | 7 | colour prints and photographs with faded dyes: lifted blacks, low contrast, a shift |
| strong_cast | 6 | heavy yellow-orange, red-magenta or blue-magenta shift |
| colour_ok | 5 | colour photographs in good condition: negative control, should barely change |
| bw | 12 | black-and-white prints, neutral to slightly warm |
| sepia | 12 | toned or yellowed monochrome prints (albumen, toned silver, cards) |
| dark | 9 | underexposed or very dark prints, monochrome and colour |

- Short types:
  - Faded colour: of the 7, two (faded-03, faded-04) are uploader-edited rescue scans whose black point is already set. Faded-06 and faded-07 are only mildly faded. Clear, unedited faded prints are 3-5.
  - Strong cast has 6. Three are 1960s-70s slides (same dye fading, no paper), and two (cast-04, cast-05) are uploader-edited rescue scans.
  - Why short: openly licensed scans of colour-shifted prints are rare. Flickr Commons and NARA files carry "no known restrictions", which is not a licence, so they are left out.
- Slides in the colour types: faded-05, cast-02, cast-03, cast-06 and dark-02. The manifest marks them.
- Every type was assigned by eye and medium, never from the numbers. t01's classifier is judged against these labels.
- Licences:
  - Public domain: 23, each with a named template.
  - CC0: 14, of which 9 are Met Open Access.
  - CC BY 2.0: 5.
  - CC BY-SA: 9 (3.0, 3.0 de and 4.0).
  - Images are not redistributed; only links and numbers are committed.
- manifest.csv holds, per image: id, type, medium, source, description page, the exact file downloaded,
  the licence or rights statement, and why it was chosen. numbers.csv holds the measurements.
- The images stay outside git, in /data/immascan-probe/restore-set/images/<id>.jpg.
- Preparation:
  - Each image is the archive's file, at up to 960 px (Commons thumbnail) or the Met's web-large copy, saved as sRGB JPEG.
  - A uniform museum backdrop was trimmed on 9 of them; paper borders and mounts are kept.
  - Several Guatemala prints were left out because the uploader had converted them to black and white.

## Measurements
All measurements are taken inside the paper border (`restore.inset`), on a 1000 px copy (the app also measures a ~1 Mpx copy):
- cast: ΔE from grey (LAB a*/b* median) of the near-neutral midtones, using the app's `_neutral_mask`.
  It is n/a when the print has no near-neutral midtones (cast-01).
- clip_lo / clip_hi: % of pixels with any channel at 0 / at 255.
- l_range: LAB L 99th minus 1st percentile. l_sd: RMS contrast.
- chroma: mean LAB chroma.
- tone_chroma: chroma of the mean a*/b*, i.e. how strongly the print leans to one hue (for example a sepia tone).
  tone_hue is its angle, given per print in the CSV.
- hue_spread: 1 - the mean resultant length of the hues of the colourful pixels. 0 means one hue; ~0.5 is a normal scene.
- fade, auto on: today's fade score, and whether it reaches FADE_MIN (0.09). That is the rule that switches
  restoration on by itself when auto correction is on.

To reproduce: `uv run python -I tools/restore_probe/measure.py reports/20261214_0357_restore-presets/manifest.csv [sheets dir]`.
It rewrites numbers.csv, prints the medians and writes the sheets to
/data/immascan-probe/restore-set/sheets/<type>.jpg, or to the given folder. Each sheet has one row per print
with the original, today's correction and, since t01, the automatic choice (column `auto`, the preset in
`pick`). The sheets stay outside git. The table below is the t00 baseline; the outcome after t01–t03 is at
the end.

## Baseline: medians per type, original vs today's correction forced on
| type | variant | n | auto on | fade | cast | clip_lo_pct | clip_hi_pct | l_range | l_sd | chroma | tone_chroma | hue_spread |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| faded_colour | original | 7 | 1 | 0.00 | 3.62 | 0.14 | 0.01 | 83.07 | 26.34 | 13.82 | 8.24 | 0.53 |
| faded_colour | faded_colour | 7 | 1 | 0.00 | 3.73 | 1.76 | 1.28 | 97.49 | 28.82 | 12.86 | 6.06 | 0.51 |
| colour_ok | original | 5 | 0 | 0.00 | 4.58 | 0.20 | 0.22 | 90.06 | 25.55 | 13.27 | 5.72 | 0.52 |
| colour_ok | faded_colour | 5 | 0 | 0.00 | 4.85 | 2.02 | 1.60 | 97.61 | 28.01 | 13.37 | 6.84 | 0.54 |
| strong_cast | original | 6 | 3 | 0.08 | 13.45 | 0.04 | 0.59 | 72.03 | 20.84 | 31.20 | 20.25 | 0.04 |
| strong_cast | faded_colour | 6 | 3 | 0.08 | 3.08 | 2.89 | 3.06 | 97.66 | 26.43 | 22.75 | 13.91 | 0.34 |
| bw | original | 12 | 0 | 0.00 | 2.71 | 0.00 | 0.02 | 79.04 | 21.39 | 4.36 | 4.17 | 0.00 |
| bw | faded_colour | 12 | 0 | 0.00 | 0.41 | 0.71 | 0.68 | 97.14 | 27.82 | 1.52 | 0.93 | 0.06 |
| sepia | original | 12 | 4 | 0.01 | 12.28 | 0.01 | 0.06 | 67.80 | 20.98 | 13.45 | 13.11 | 0.02 |
| sepia | faded_colour | 12 | 4 | 0.01 | 4.57 | 1.08 | 1.25 | 97.02 | 30.98 | 7.14 | 5.52 | 0.08 |
| dark | original | 9 | 0 | 0.00 | 1.50 | 0.01 | 0.06 | 81.73 | 16.99 | 6.02 | 4.07 | 0.04 |
| dark | faded_colour | 9 | 0 | 0.00 | 1.52 | 1.48 | 0.70 | 94.72 | 20.03 | 3.72 | 1.98 | 0.37 |

"auto on" is a count: the prints today's rule would switch on. The other columns are medians.

## Findings for t01
1. Today's automatic rule switches on for faded-02 only, among the faded prints.
   - It switches on for:
     - 1 of 7 faded colour prints (faded-02).
     - 3 of 6 strong casts (cast-02, cast-03, cast-06).
     - 4 of 12 sepia prints (sepia-02, -04, -07, -10), where it would strip the tone.
   - It stays off, correctly, for all 5 colour_ok controls, all black-and-white prints and all dark prints.
   - Why the unedited faded scans are missed. The "lifted black" test wants the darkest channel's
     0.5th percentile in 0.025-0.25:
     - faded-01, -05 and -06 sit just below it (0.012-0.024).
     - faded-07 is lifted (0.047), but its channel drift (0.067) is under FADE_MIN.
     - The two edited scans have 0.000.
   - Caution: the clear faded set is small (3-5), and the controls show that loosening the rule would also
     touch good photographs. Under R3 the pick is applied, so a new rule must be checked against colour_ok.
2. Separating the types, from the measured ranges on the originals:
   - hue_spread:
     - bw 0.00-0.01 and sepia 0.00-0.06.
     - faded 0.05-0.79 and colour_ok 0.14-0.70.
     - Strong cast (0.02-0.40) overlaps both; its chroma (15-52) and near-neutral cast (8-22) set it apart.
       colour_ok has chroma 10-17 and cast 2.6-7.5.
   - Sepia vs bw: sepia tone_chroma is 7.0-20.7 and bw 0.0-11.0. The overlap (warm silver prints) needs a
     threshold the user confirms on the sheets.
   - Dark: mean L is 13.6-35.4, against at least 34.8 for every other type, a small overlap near 35. The
     L 99th percentile (dark 58-100) and the type's monochrome or colour stats help.
3. Forced on, today's correction acts as a "neutralise and stretch" preset, with costs:
   - Strong casts drop from a median 13.5 to 3.1 ΔE.
   - L range goes to ~97 on every type, and clipping rises to 1-3 % per end (2.9 / 3.1 % on strong casts).
     That makes gentler end points per preset a candidate.
   - The good colour photographs move little: cast 4.6 → 4.9, range 90 → 98, but clipping goes 0.2 → 2 %.
   - Sepia loses its tone (tone_chroma 13.1 → 5.5). That is "Sepia to neutral"; sepia needs "keep tone"
     as its default.
4. Dark prints get darker, not lighter. Mean L falls on 7 of 9 (for example 30 → 16 and 21 → 12).
   - The L stretch moves the black point down, and nothing lifts the midtones.
   - The Dark preset needs a midtone (gamma) lift on L.
5. Warm scenes: cast-06 (a sunset on a faded slide) goes from cast 22.5 to 12.3. CAST_DEAD_ZONE keeps some
   warmth; the user should judge on the sheet whether that is enough.

## Limits
- The sample is small and unbalanced (5-12 per type) and made of archive scans. Those are cleaner than a
  home flatbed scan of an album print, and some are uploader-edited. The synthetic aged prints (t03) give
  exact before/after numbers.
- With no ground truth there is no ΔE "error". Cast is the distance of the near-neutral areas from grey,
  a proxy that a coloured scene can also move.
- Images are at 960 px (Commons) or web-large (Met). Numbers come from a 1000 px copy, as in the app;
  two files (faded-01, faded-07) are smaller than that, 658 and 675 px.

## Outcome after t01–t03 (automatic restoration, current rules)
The `auto` rows in numbers.csv apply the preset the automatic pick chooses, or nothing. The rules, thresholds
and trade-offs are in the README ("How automatic restoration chooses a preset"). The user decided the
following on 2026-12-14 from the contact sheets:
- The sepia threshold stays as it is. bw-05 and bw-10 are picked as Sepia, which keeps them closer to the
  originals.
- Dark prints (mean L below 32) get Faded colour, and the reason says so. The Dark preset and its midtone
  lift are only picked by hand.
- A kept tone keeps its full strength (the t01 look).

Medians per type, automatic choice:

| type | n | cast | clip_lo_pct | clip_hi_pct | l_range | chroma | tone_chroma |
|---|---|---|---|---|---|---|---|
| faded_colour | 7 | 3.73 | 1.76 | 0.97 | 96.56 | 12.83 | 6.06 |
| colour_ok | 5 | 4.58 | 0.20 | 0.22 | 90.06 | 13.27 | 5.72 |
| strong_cast | 6 | 3.23 | 2.15 | 1.82 | 96.88 | 22.78 | 13.91 |
| bw | 12 | 0.00 | 0.13 | 0.11 | 92.20 | 0.04 | 0.03 |
| sepia | 12 | 15.93 | 0.93 | 0.94 | 84.87 | 15.21 | 14.89 |
| dark | 9 | 1.52 | 1.48 | 0.70 | 94.72 | 3.72 | 1.98 |

- **Colour prints in good condition:** all 5 stay exactly as scanned.
- **Sepia:** the tone is kept (tone chroma 13.1 → 14.9) and contrast comes back (L range 68 → 85).
- **Black and white:** the prints come out neutral, with less clipping than today's correction.
- **Strong casts:** removed as well as by today's correction, with less clipping.
- **Dark:** the prints get exactly Faded colour.
- **Picks against the labels:** these are in-sample, because the thresholds were set on this set.
  - colour_ok: 5 of 5 get nothing.
  - strong_cast: 6 of 6 get Strong colour cast.
  - sepia: 12 of 12 get Sepia.
  - bw: 10 of 12 get Black and white; bw-05 and bw-10 get Sepia.
  - dark: 8 of 9 are picked as dark and get Faded colour; dark-05 gets Black and white.
  - faded_colour: 4 of 7 get Faded colour. faded-03 and faded-04 (uploader-edited) get nothing, and the
    faded-05 slide gets Strong colour cast.

Synthetic aged prints, which have a ground truth, are measured in synthetic.csv (`tools/restore_probe/synthetic.py`,
generated from `apps/api/tests/aged.py`). The test scene and a public-domain photo are aged the way each print
type ages, then restored with the matching preset, with Faded colour as a baseline and with what automatic
restoration applies.

| Print type | Aged | Its preset | Faded colour | What automatic restoration applies |
|---|---|---|---|---|
| Faded colour | 9.4, 12.5 | 0.7, 1.5 | 0.7, 1.5 (the same preset) | 0.7, 1.5 |
| Yellowed (Strong colour cast) | 22.0, 21.5 | 0.6, 1.1 | 0.6, 1.4 | 0.6; the portrait 20.0 (picked as Sepia, tone kept) |
| Magenta (Strong colour cast) | 27.0, 24.7 | 0.6, 1.2 | 0.6, 1.4 | 0.6, 1.2 |
| Black and white | 7.8, 12.9 | 4.2, 0.2 (colour left 0.03) | 4.4, 1.2 (colour left 0.5) | 4.2, 0.2 |
| Sepia, tone kept | 11.5, 15.7 | 5.1, 3.9 | 17.3, 14.6 | 5.1, 3.9 |
| Sepia to neutral | 12.6, 19.3 | 3.7, 0.2 (colour left 0.04) | 4.5, 1.4 (colour left 2.1, 0.6) | 18.2, 13.4 (automatic keeps the tone) |
| Dark | 31.1, 26.0 | 4.2, 3.7 | 0.9, 1.7 | 0.9, 1.7 (dark prints get Faded colour) |

Mean CIE76 ΔE to the clean picture, scene and photo, from `synthetic.csv`. Read it honestly:

- **Where a preset beats Faded colour:** only where it does something Faded colour cannot. Black and white and Sepia to neutral take all colour out, Sepia keeps the tone, and the tests check exactly that.
- **Strong colour cast:** on these casts it is no better than Faded colour (equal on the scene, 0.2–0.3 better on the photo).
- **Dark:** on its own synthetic print the Dark preset is worse than Faded colour. Its midtone lift overshoots a simple underexposure. That matches the user's choice: automatic restoration never picks Dark.
- **The automatic miss:** the yellowed portrait is taken for Sepia and stays almost uncorrected (ΔE 20.0). That is the README trade-off for orange or yellow colour prints.
Sheets of the current state: /data/immascan-probe/restore-set/sheets/t03/<type>.jpg.
