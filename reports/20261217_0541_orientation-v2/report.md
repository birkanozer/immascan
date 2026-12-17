# Orientation model v2: DINOv2 backbones compared, head trained, v1 kept as default

Milestone m15. Plan and rulings: `plans/20261217_0541_m15-orientation-v2/plan.md`. Code:
`tools/orientation/features.py`, `train_head.py`, `evaluate.py`; server side: `imaging._probs_v2`.
Model card: `models/orientation/MODEL_CARD.md` (v2 section).

## Verdict

- **ViT-S/14 v2 misses the clean target:** 93.2 % clean, 92.3 % with the old-print look on the full test split, 512 of whose photos chose the head design (94.0 % / 93.0 % on 512 untouched test photos; target 95 % / 90 %; v1 90.2 % / 88.4 %).
- **It is still better than v1 everywhere:** +3 / +4 points top-1, 20-23 % of photos flagged "orientation unsure" instead of 32-40 %, and confident wrong turns close to v1's (0.40 % / 0.55 % vs 0.48 % / 0.37 %; more with the old-print look).
- **ViT-B/14 is above the target on 512 untouched test photos** (96.1 % clean, 96.3 % old-print look, ±1.7 points, from 1,024 training photos) but costs ~3.3x ViT-S on the CPU; at ~1.8 s per photo it alone would break NFR-3 (x86: split + orient + colour of a 4-print page in 5 s).
- **Decision:** v1 stays the default. v2 on ViT-S ships opt-in (`IMMASCAN_ORIENTATION=v2`): its head is 26 KB on top of the DINOv2-S file the image already has for near-duplicates. ViT-B is measured, not shipped.

## Setup

- **Photos:** the v1 list, re-downloaded with the same seed (this host had lost the cache): 50,985 CC BY 2.0 Open Images photos, split by author 45,841 / 2,423 / 2,721. Re-running v1's `evaluate.py` on it gave 90.21 % / 88.35 % (report v1: 90.2 / 88.4), so data and old-print seeds match.
- **Backbones:** the onnx-community 8-bit exports of `facebook/dinov2-with-registers-small` (24 MB, the file the API already runs) and `-base` (91 MB, revision `fcd05020`), Apache-2.0, run with onnxruntime on the CPU as the API would run them.
- **The 8-bit export quantizes per batch.** A photo's tokens alone and in a batch of 4 differ by up to 1.9 (values ~1). So features were taken exactly as the API runs the backbone: one batch = the 4 quarter turns of one view.
- **Features:** per view and turn, CLS plus the 16 x 16 patch tokens averaged to a 4 x 4 grid, float16, stored once outside the repo.
  - Training photos: one random crop (75-100 % per side), mirror and, on 60 %, the old-print look (`augment.py`), at its 4 turns.
  - Test and validation photos: clean and with the old-print look (seed = index, as in v1's evaluation).
- **Head:** a linear score per turn ("how upright does this look"), softmax over the photo's 4 turns, cross-entropy on the upright one; AdamW, OneCycle, 30 epochs, CPU, seconds to minutes.
  - **Design choice:** a 4-class head averaged over the turns (v1's scheme) reached only ~91 % / ~89 % on the same features.
  - **Temperature:** fitted on validation and folded into the weights (S: 1.95).
- **Budget:** the host (i5-9300H, shared with other work, load 7-11) did all of it on 4 CPU threads. Features for the full 45,841 training photos would have taken ~23 CPU-hours for S alone, so:
  - t01 compared S and B at 512 and 1,024 training photos;
  - S got 6,144 for the final head.

## Comparison (t01)

Listwise linear head. Accuracy is per photo over all 4 turns. Test photos 0-511 helped pick the head design and photos 512-1023 did not. "Unsure / wrong-sure" is at p 0.9.

| Backbone | Train photos | Test photos | Clean top-1 | Old-print top-1 | Clean unsure / wrong-sure | Old-print unsure / wrong-sure |
|---|---|---|---|---|---|---|
| v1 (MobileNetV3-S, 4-turn avg) | 45,841 | 0-511 | 89.8 % | 88.2 % | 28.5 % / 0.59 % | 34.9 % / 0.68 % |
| S | 512 | 0-511 | 93.6 % | 90.2 % | (temperature unreliable) | |
| S | 1,024 | 0-511 | 93.4 % | 90.0 % | 23.2 % / 0.59 % | 27.5 % / 0.59 % |
| S | 2,048 | 0-511 | 94.3 % | 91.0 % | 18.9 % / 0.78 % | 20.5 % / 0.78 % |
| B | 512 | 0-511 | 96.9 % | 96.7 % | 10.5 % / 0.78 % | 10.9 % / 0.98 % |
| B | 1,024 | 0-511 | 97.3 % | 96.5 % | 12.5 % / 0.00 % | 12.5 % / 0.39 % |
| B | 1,024 | 512-1023 | 96.1 % | 96.3 % | 36.1 % / 0.20 % (temperature over-raised, see below) | 37.7 % / 0.20 % |
| S (final) | 6,144 | 512-1023 | 94.0 % | 93.0 % | 21.3 % / 0.39 % | 25.0 % / 0.39 % |

Temperatures for the rows up to 2,048 photos came from a held-out tenth of the training photos (no validation features yet; 50-200 photos, so their unsure columns are rough); B at 1,024 on photos 512-1023 used the final rule on 102 photos and came out at 2.6, hence its high unsure share. Top-1 does not depend on the temperature. v1's row counts each turn on its own; v2 gives all 4 turns of a photo one answer (one batch).

S learning curve on validation (512 photos): 94.3 % / 92.4 % at 2,048 photos, 94.5 % / 92.4 % at 4,096, 94.7 % / 92.8 % at 6,144: flat.

## Cost

`orientation_probs` on a 640 px photo, onnxruntime CPU at the API's 2 intra-op threads, i5-9300H (x86), one process each; peak RSS is the whole process (numpy, OpenCV, onnxruntime and the model):

| | Model files | ms per photo, host load ~4-5 | ms per photo, host load ~17 | Peak RSS |
|---|---|---|---|---|
| v1 (MobileNetV3-S, 4 turns) | 6.1 MB | 15-22 (v1 report, evaluate.py) | 36 | 176 MB |
| v2 S (DINOv2-S 8-bit, 4 turns + head) | 24.4 MB (already in the image) + 26 KB | ~550 | 1,324 | 254 MB |
| B (DINOv2-B 8-bit, 4 turns, pass only) | 91 MB | ~1,800 | 4,055 | 407 MB |

The host was shared with other work throughout. The ratios hold (S ≈ 30x v1, B ≈ 3.1-3.3x S); the absolute numbers do not.

- **NFR-3, x86:** split + orient + colour of a 600 dpi page with 4 prints in 5 s. Orientation alone is 4 photos x ~0.55 s ≈ 2.2 s with S and ≈ 7 s with B.
- **NFR-3, Pi 5:** ≤ 15 s. No Pi was measured. If a Pi 5 is 2-3x slower than this laptop for int8 matrix work, orientation alone is ~4-7 s per page with S and ~15-20 s with B.

## Final v2 (t02): ViT-S, full test set

2,721 photos (photos 0-511 chose the head design; on the untouched photos 512-1023 the final head gets 94.0 % clean, 93.0 % old-print look), cached features (the batches the API runs). Temperature from validation: confident errors at p 0.9 held to ≤ 0.5 % on validation for each condition.

| | Clean top-1 | Clean unsure / wrong-sure | Old-print top-1 | Old-print unsure / wrong-sure |
|---|---|---|---|---|
| v1, shipped (4-turn average, p ≥ 0.9) | 90.2 % | 31.6 % / 0.48 % | 88.4 % | 39.8 % / 0.37 % |
| v2 S, p ≥ 0.8 | 93.2 % | 15.1 % / 1.18 % | 92.3 % | 16.6 % / 1.18 % |
| **v2 S, p ≥ 0.9 (the API's cut)** | **93.2 %** | **20.4 % / 0.40 %** | **92.3 %** | **22.5 % / 0.55 %** |
| v2 S, p ≥ 0.95 | 93.2 % | 25.5 % / 0.22 % | 92.3 % | 28.6 % / 0.22 % |

**Check through the API's code path** (`evaluate.py --model orientation-v2.npz --limit 256`, `IMMASCAN_ORIENTATION=v2`: every photo at each of its 4 turns through `imaging.orientation_probs`, so each turn is its own resize and batch). It agrees with the stored features on the same 256 photos:

| Same 256 test photos | Clean top-1 | Clean unsure / wrong-sure | Old-print top-1 | Old-print unsure / wrong-sure |
|---|---|---|---|---|
| Stored features | 92.6 % | 21.1 % / 0.00 % | 91.8 % | 20.3 % / 1.17 % |
| API code path | 92.8 % | 20.9 % / 0.39 % | 91.7 % | 20.3 % / 1.07 % |

The API path took 460-690 ms per photo on the shared host.

## Decision and wiring

- **Default:** v1 stays the default, per the task's rule (below target: not the default) and NFR-3.
- **v2 is opt-in:** `IMMASCAN_ORIENTATION=v2` (`config.Settings`, `v1` | `v2`). It is used only when its head (`orientation-v2.npz`) and the DINOv2-S file are present and match their sha256 pins; otherwise v1 is used, and without v1, faces alone.
- **Release asset:** the head is `orientation-v2/orientation-v2.npz`, fetched by the image build and `scripts/dev_models.sh` and skipped while unpublished, like v1. Publishing it is the maintainer's call.
- **Attribution:** v1's `images.csv` (v2 used a subset of that list).
- **What the API runs:** `embeddings.prep` and `embeddings.tokens` (split out of `embed`, which stays bit-identical), then `imaging.pool_tokens` and a numpy dot product.

## Not done

- A Raspberry Pi measurement. Every timing here is x86.
- Real scanned prints. As for v1, the old-print look is simulated.
- ViT-B with more data, its own validation set and calibration. B was stopped at 1,024 training photos.
- An fp32 backbone. The 8-bit export moves tokens noticeably.
- A finer grid than 4 x 4, the registers as features, and S trained on all 45,841 photos. S's curve is flat, so little is expected from more data.
- Sharing one backbone pass between orientation and the near-duplicate vector. They see different pixels: the cut before restore versus the rendered photo.
