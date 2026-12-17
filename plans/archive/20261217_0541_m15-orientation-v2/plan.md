# m15-orientation-v2: orientation on frozen DINOv2

Goal: a better photo orientation classifier than orientation-v1 (90.2 % clean / 88.4 % old-print
look held-out) by putting a small head on a frozen DINOv2 backbone with registers (Apache-2.0).
Target ≥ 95 % clean / ≥ 90 % old-print look, four-turn averaged. orientation-v1 stays the fallback.
Run unattended (night run): rulings are recorded here, not asked.

## Tasks

- [x] t01 Compare DINOv2 ViT-S/14 and ViT-B/14 with registers (onnx-community 8-bit exports) as
  frozen backbones on the same held-out photos, clean and with the old-print look; timings on
  the CPU with the API's thread count; pick one (or S with B optional).
- [x] t02 Train the head on the stored features of the CC BY 2.0 Open Images set (`data.py`),
  evaluate through the API's own code path, and wire it into the API like orientation-v1 (pinned
  file, fetched by `dev_models.sh` and the image build, never in git) if it reaches the target;
  else report and keep v1 the default.

## Rulings

- The v1 training cache was gone from this machine; `data.py` re-downloaded it with the same
  seed and count, giving the same 50,985 photos and the same author split (45,841 / 2,423 /
  2,721). `data.py` now fetches test and validation photos first.
- Backbones are the 8-bit ONNX exports, the files the API would run, not fp32 PyTorch: numbers
  then hold for what ships. ViT-S is the file the API already has for near-duplicates
  (`embeddings.py`), so v2 needs only the head on top of it.
- The 8-bit export quantizes activations per batch, so a token depends on its batch mates
  (b1 vs b4 up to 1.9 apart). Features are extracted exactly as the API runs the backbone: one
  batch = the 4 quarter turns of one view.
- CPU budget: on this host (i5-9300H, shared), S takes ~420 ms and B ~1250 ms for 4 turns at 4
  threads. Features for all 45,841 training photos would be ~23 CPU-hours for S alone, so t01
  compares S and B on a subset (1,024 test photos, 4,096 training photos, one random crop per
  photo at its 4 turns), and S alone gets more data in t02 only if its learning curve still
  rises.
- Features are stored once (CLS + the patch tokens averaged to a 4 x 4 grid, float16) under
  `~/.cache/immascan/orientation-v2/`, outside git and outside /tmp; the head trains on them on
  the CPU in minutes (a torch CPU venv there, not the repo env).
- The head is stored as `.npz` (w0, b0, w1, b1, ...) and applied in numpy: no second ONNX
  session; the backbone session is shared with near-duplicates (`embeddings.prep` / `tokens`,
  `embed()` checked bit-identical after the split, so the embedding model id stays).
- Head design (chosen on the first 512 test photos at 2,048 training photos, before a
  validation set existed): the headline 93.2 % / 92.3 % covers the full 2,721-photo test split,
  of which those 512 photos chose the design; on the untouched photos 512-1023 the final head
  gets 94.0 % / 93.0 %. A 4-class
  head averaged over the 4 turns (v1's scheme) gave ~91 % / ~89 %; a listwise head that scores
  each turn's uprightness and takes a softmax over the 4 turns of one batch gave ~94.5 % /
  ~91 %. Linear and a 256-unit MLP were alike, so the head is linear (6,528 weights).
- Temperature: lowest NLL on 512 author-disjoint validation photos, then raised until
  confident errors at p 0.9 are at most 0.5 % for clean and old-print look apart, since the
  0.9 cut (`ORIENT_SURE`) is shared with the v1 fallback. Folded into the weights.
- t01 result: at the same 1,024 training photos ViT-B is far better (97.3 % / 96.5 % vs 93.4 %
  / 90.0 % on test photos 0-511; 96.1 % / 96.3 % on the untouched photos 512-1023) but ~3.3x
  slower. ViT-S plateaus (validation clean 94.3 / 94.5 /
  94.7 % at 2,048 / 4,096 / 6,144 photos); the final S head uses 6,144: 93.2 % / 92.3 % on the
  full test set. B's extraction stopped at 1,024 training photos.
- Default: the task rule (below target: not the default) keeps v1 the default. S misses 95 %
  clean; B is above the target on 512 untouched photos but at ~1.8 s per photo (2 threads, x86) a page of 4 prints spends
  ~7 s on orientation alone, against NFR-3's 5 s for split + orient + colour on x86 (≤ 15 s on a
  Pi 5). v2 (S) ships opt-in: `IMMASCAN_ORIENTATION=v2` (`config.Settings`); used only when its
  head and the DINOv2 file match their pins, else v1. B is measured, not shipped (BACKLOG Later).
- Evaluation: `evaluate.py` through `imaging.orientation_probs` costs 16 backbone passes per photo
  and condition for v2 (~4 h for the test set), so the full-set numbers come from the stored
  features (the same batches the API runs); `evaluate.py` checks them on 256 test photos.
- Release asset: `orientation-v2/orientation-v2.npz` (26,610 bytes); the attribution list is v1's
  `images.csv` (v2 used a subset of it). Publishing it needs the maintainer, as for v1; until
  then the image build skips it and the API uses v1 even with the setting.
