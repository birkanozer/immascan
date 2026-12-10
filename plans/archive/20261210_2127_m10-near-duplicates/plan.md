# m10-near-duplicates — plan

Outcome: near-duplicate scans are found even when rotated, re-cropped or recoloured, using an
image embedding next to the perceptual hashes. Estimate: ~2.5 h (2 tasks).

Inputs: research imaging report §5 (DINOv2 / SigLIP2, Apache-2.0 code and weights), m03
duplicate code (pHash/dHash, export_hashes), 03 data model.

## Rulings
- Model: DINOv2 ViT-S/14 (Apache-2.0) exported to ONNX (or an existing ONNX export with a
  verified licence), CLS embedding of the oriented render at 224 px; fetched at build with
  sha256 like the other weights; CPU only.
- Storage: embeddings for photos and for export hashes (new columns or a small table via
  migration 0004); cosine ≥ 0.95 duplicate, 0.90–0.95 possible (tuned on synthetic rescans:
  rotation, crop ±5 %, colour, JPEG); hashes stay as the fast first check.
- Never auto-delete; same warning UI as m03, with the reason shown.

## Tasks
- t01 embeddings: model + inference job after render, storage, thresholds tuned with a
  synthetic rescan set, tests.
- t02 integration: duplicate decision uses hash OR embedding, export_hashes keep embeddings,
  UI reason text, weights stage + dev_models.sh, docs.

## Updates (2026-12-11)
- Model is DINOv2 ViT-S/14 with registers. ViT-B and orientation training are m15 (later): keep the
  embedding module model-agnostic (model_id stored with each vector) so m15 can switch models.
- Next free migration is 0004.
- Pi: inference runs in the existing job queue after render; measure amd64 time per photo and note
  arm64 as estimated.
