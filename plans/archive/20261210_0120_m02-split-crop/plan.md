# m02-split-crop — plan

Outcome: a scanned page becomes separate, straight, correctly oriented photos (master crops),
with an editor to fix boxes and rotation and a before/after view. Estimate: ~5 h (4 tasks).
Actual: (filled at release).

Inputs: specs (01 FR-10..12, FR-15, FR-16, NFR-2/3; 02 pipeline steps 1–4; 07 Split + Review
screens), research `reports/20261209_2057_research-imaging/report.md` §1–2, 6 (classical OpenCV
split, YuNet 4-rotation vote, pyvips for page I/O, memory limits), ADR 0007; probe report (real
pages: white-bordered prints on a white lid, rotated 90°/180°). Schema exists (m01/t02).

## Rulings
- Parallel with m04/m06 on its own branch off the m01 schema. Scan rows come from m01's
  `save_scan`; until m01 merges, tests create scan rows and files directly.
- Never hold a full-res page as a float array: pyvips loads, builds a ~100 dpi preview; OpenCV
  works on the preview; crops are cut from the full-res file with pyvips (rotate once).
- Detection must handle white-bordered prints on a white lid (the real test page): use
  gradient/edge + shadow cues and the thin grey print edge, not only colour thresholds; touching
  prints are split along the gap.
- YuNet (MIT) weights ship in the image (models/ dir, sha256-pinned, SOURCES.md with licence);
  no faces → `orientation_unsure`.
- Real test page lives in `/data/immascan-probe` (outside the repo) for manual checks only;
  golden tests use synthetic pages generated in tests.
- Master crop format: TIFF (8-bit from JPEG sources, 16-bit when the source is), written with
  pyvips.

## Tasks
- t01 ingest + synthetic pages: preview generation job after save_scan (`scans/<id>.preview.jpg`),
  synthetic page generator in tests (prints with borders at angles, touching pairs, white-on-white,
  dark-sheet case).
- t02 detection + deskew + crops: detect rects on the preview, scale to full res, deskew refine,
  write master crops + photos rows (status review); `POST /api/scans/{id}/detect`,
  `PUT /api/scans/{id}/rects`; golden tests (IoU ≥ 0.95, angle error ≤ 0.5°); manual check on the
  real probe page.
- t03 orientation: YuNet vote on 4 rotations of a downscaled crop, rotation stored per photo,
  rotate actions (`PATCH /api/photos/{id}` rotation), render/preview images served
  (`GET /api/photos/{id}/image?variant=`).
- t04 UI: Split screen (preview with draggable/rotatable boxes, add/delete, re-detect, accept),
  Review screen skeleton (photo, prev/next, rotate buttons, orientation-unsure chip) and the
  before/after compare component (split slider + hold `\`), keyboard operable; EN/TR.
