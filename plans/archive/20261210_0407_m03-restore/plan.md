# m03-restore — plan

Outcome: every photo can get ImmaScan's own colour restoration and dust/scratch removal,
non-destructively, with before/after compare, and near-duplicate scans are flagged.
Estimate: ~4 h (4 tasks). Actual: (filled at release).

Inputs: specs (01 FR-13, FR-14, FR-15, FR-16, FR-17; 02 pipeline steps 5–9; 03 photos colour/dust/
phash/dhash/duplicate fields, export_hashes; 07 Review panel), research
`reports/20261209_2057_research-imaging/report.md` §3–5 (classical colour, top-hat/median-diff
dust + Telea, MI-GAN ONNX MIT, pHash+dHash after orientation), ADR 0007. Built on m02 (master
crops, rotation, `imaging.render`, Review screen with before/after).

## Rulings
- Non-destructive: settings live on the photo row (colour JSON, dust JSON + mask file); the
  render is rebuilt from the master by `imaging.render` whenever settings change (job).
- Colour statistics from a downsampled copy, applied as a LUT to full res (pyvips maplut / NumPy
  on tiles); strength slider 0–100 blends original and corrected.
- Dust is opt-in per photo: detect → mask preview → user edits/approves → inpaint. Telea for
  small specks; MI-GAN (MIT code + weights, ONNX, sha256-pinned, SOURCES.md) for larger defects,
  tiled at 512 px.
- Duplicates: pHash + dHash of the oriented render (not of the master), Hamming ≤ 6 duplicate,
  7–12 possible; compared against photos still in ImmaScan and export_hashes; warn only.
- Before/after compare (m02 component) shows original master vs current render for every step.

## Tasks
- t01 render pipeline: settings fields in PATCH, render job, cache invalidation, previews;
  golden tests that render is deterministic.
- t02 colour restoration: percentile stretch, neutral balance (xphoto white balance), per-channel
  gamma, LAB levels, optional CLAHE; strength; golden test: synthetic fade reversed within ΔE.
- t03 dust: detection mask (top-hat + median-diff), mask editor (brush add/erase) in Review,
  Telea + MI-GAN inpaint; golden: synthetic specks recall ≥ 0.9, no change outside the mask.
- t04 duplicates: hashes on render, comparisons, `duplicate_of`/`duplicate_level`, Review chip
  "possible duplicate of #n" with compare; export_hashes written by m06 on export.
