# m25-restore-presets — distinct presets and Pi speed

Branch `feature/m25-restore-presets` from dev at v1.19.1. Unattended night-run milestone: the agent makes the
rulings below and records them; the user reviews at milestone exit. Measurements:
`reports/20261217_0727_presets/` (`before.txt` / `after.txt` from `tools/restore_probe/distinct.py` on v1.19.1
and on this branch, `synthetic.csv`); the write-up (`report.md`) is added by the orchestrating session
(the implementing agent may not write report files).

## Tasks

- [x] t01 Strong colour cast distinct from Faded colour: channel gamma from the whole picture (equal geometric
  means: a dye that faded more than the others is a power on its channel), not from the near-neutral fifth.
  New synthetic aging "dye fade"; test that only Cast undoes it.
- [x] t02 Dark distinct and not worse: lift target 0.45 → 0.40 (the stretch alone gives an underexposed print its
  median back, 0.45 overshot it). New synthetic aging "printed dark" (midtones sunk, whites kept); test that
  only Dark lifts it.
- [x] t03 Yellowed colour portrait not taken for Sepia: a one-hue print also needs its colours on the tone's
  hue line (`cross`, MONO_CROSS 4.5; real sepia 1.2–3.8, the portrait 5.4). Pick stores `cross`.
- [x] t04 Kept-tone clipping and preview edge misses: a gamut move toward the grey of the same luminance (in
  encoded sRGB) replaces the last-lightness-unit knee and the channel clip; the finer 65³ table is used for
  kept tones and steep stretches. The kept-tone parity bound drops from max 34 to the normal 4 levels.
- [x] t05 "Same as X": `GET /api/photos/{id}/colour/presets` returns which presets look alike on the photo
  (99 % of pixels within 3 levels on a ~150 kpx copy, each preset fitted on it); the strip shows "Same as …"
  under a preset that looks like an earlier one.
- [x] t06 Local-contrast preview speed: the preview-size master is kept per master file (lru 2), so a strength
  or look change no longer decodes the whole master. Exact: the same pixels as before.
- [x] t07 Colour parameters kept per master and look (lru 64), shared by the table, preview, Advanced and the
  render in the same process.
- [x] t08b Changed looks re-rendered at start (ruling 7).
- [x] t08 Re-tile masters cut before v0.8.0 (strip TIFFs): a one-off `masters_retile` job at start, same pixels,
  skipped under a running split/crop of the scan, marked done in the setting `masters_tiled`.
- [ ] t09 Preset strip thumbnails: left in BACKLOG (ruling 6).
- [ ] Review tool row: untouched, waits for the user's sign-off (BACKLOG line kept).

## Rulings (agent, 2026-12-17)

1. Both presets made distinct, none hidden: each beats Faded colour clearly on its own synthetic print and
   differs from it on the real strong-cast and dark scans (numbers in the report). The hide-but-keep-valid
   fallback was not needed.
2. Strong colour cast trades a little on casts the stretch already undoes (ΔE 0.6–1.4 → 1.3–2.3, still well
   under the 5 target) for dye fades it could not (ΔE 7.3–10.9 → 4.6–5.2): it also balances a scene's own
   overall tint. The automatic pick still chooses it for strong casts.
3. Dark stays manual: the automatic pick still gives dark prints Faded colour (user ruling 2026-12-14). Its
   lift is milder now; the report lists the real dark scans for the user's look at milestone exit.
4. "Same as" compares presets as a tap applies them (no overrides, the default tone), on a small copy fitted
   on its own: ~0.6 s on the loaded x86 box instead of ~3 s for five full fits. Not cached server-side; the
   browser keeps the answer per photo and crop.
5. Preview speed: server-side cache of the preview-size master (exact) rather than blending strength in the
   browser (the browser's preview is a JPEG of another resize, so a blend would not be exact).
6. Parameters are kept in memory per process, not in the DB: the render job's one fit (~0.6 s) is small next
   to a full-resolution render; the interactive path (table, preview, Advanced) is where the repeats were.
   The table itself is not cached (~40–60 ms once the fit is known). Thumbnails stay in BACKLOG because the
   strip's look belongs with the tool-row design the user has not signed off; the cost is no longer the
   obstacle (`GET /colour/presets` already renders the five looks on a small copy, ~0.6 s on x86).
7. Photos already on a changed look are re-rendered, not frozen: the render key of Strong colour cast, Dark and
   kept-tone looks carries an `m25` mark (older files never reused), and at start every review/ready photo
   whose render key differs from its settings' is queued once (also a re-tiled master, whose size and mtime
   changed). Settings are untouched; exported photos are left alone. Review, JPEG and TIFF export then agree.
