# orientation-v1: photo orientation classifier

Tells which quarter turn (0°, 90°, 180° or 270° clockwise) shows a photo upright. ImmaScan uses it
when a cut print has no clear faces (the face vote decides when it has); see `orient` in
`apps/api/src/immascan_api/imaging.py`.

| | |
|---|---|
| File | `orientation-v1.onnx`, GitHub release asset `orientation-v1` of this repo, not in git |
| sha256 | `89991849c486286ae058c116bd169419bbca7acca78d997e7f71d1ba2bffc5af` |
| Size | 6,100,160 bytes |
| Architecture | MobileNetV3-Small (torchvision), last layer replaced by 4 classes |
| Start weights | torchvision `MobileNet_V3_Small_Weights.IMAGENET1K_V1` (`mobilenet_v3_small-047dcff4.pth`; BSD-3-Clause, torchvision); ImageNet's own terms are research-oriented (dataset provenance, not the weights' licence) |
| Licence | PolyForm Noncommercial 1.0.0, like the repo |
| Input | `image`: uint8, N x 224 x 224 x 3, RGB, the whole photo squashed to 224 x 224 (aspect ignored, `cv2.INTER_AREA`) |
| Output | `probs`: float32, N x 4; index k = turn the photo k x 90° clockwise to show it upright |
| Opset | 17, fp32 (normalisation inside the graph) |

## Training data

50,985 photos (45,841 train, 2,423 validation, 2,721 test) from the Open Images V7 validation and
test subsets, every one licensed CC BY 2.0 by its Flickr author. Each photo's id, source page,
author, author profile and licence is listed in `images.csv`, published with the weights as the release asset `orientation-v1/images.csv.gz` (kept out of git for size; the training tools write it to `models/orientation/images.csv`); the photos themselves
are not in the repo. Only photos whose metadata says they need no rotation (`Rotation` 0.0) are
used. They are drawn per bucket of their human-verified image labels, up to 12,000 each: people
12,000, outdoor/urban 12,000, other (objects, food, animals, ...) 12,000, landscape 11,401 and
indoor 3,688 (all the pool has); 104 of those were left out because their author field reads like an
e-mail address or a path. Train, validation and test are split by author, so one photographer's
shoot never lands on both sides. The list is exactly the set this model was trained, validated and
tested on.

Labels are free: an upright photo turned k quarter turns counter-clockwise is class k. Training
adds random crops, mirroring and, on 60 % of the samples, an old-print look (black and white,
sepia, fading, colour cast, scan blur, grain, a paper border, a leftover tilt up to 1.5°, JPEG).
Code: `tools/orientation/` (`data.py`, `augment.py`, `train.py`, `evaluate.py`).

## Accuracy

Held-out test set (2,721 photos, author-disjoint, each at all four turns), through the API's code
path with the four turns averaged: 90.2 % top-1 clean, 88.4 % with the old-print look (the plan's
target was 95 % / 90 %, missed). The API therefore calls a photo "orientation unsure" below
p 0.9: then about 0.5 % of photos get a confident wrong rotation, and 32 % (clean) to 40 % (old-
print look) are flagged unsure; when sure the model is right 99.3 % of the time. Details and the
face-vote combination: `reports/20261210_1405_orientation-model/report.md`.

## Limits

- Photos with no natural "up" (top-down shots, textures, close-ups of flat objects) are guesses;
  the API marks them "orientation unsure" when the top probability is below 0.9.
- Trained on modern colour photos with simulated ageing, not on scanned prints.

# orientation-v2: uprightness head on DINOv2 ViT-S/14

Picks which of a photo's four quarter turns is upright. Ships in the image next to v1 (m31); a
benchmark at the first start (`apps/api/src/immascan_api/orientation.py`, 10 public-domain photos)
makes it the model for new photos when it averages under 1 s per photo on that machine, else v1
stays. It is about 30x slower than v1 on the CPU and short of its 95 % target. Settings > Orientation
model and `IMMASCAN_ORIENTATION` override the pick.

| | |
|---|---|
| File | `orientation-v2.npz`, GitHub release asset `orientation-v2` of this repo, not in git |
| sha256 | `175ecb6c792cec63cac45b767a8420619916bed477730d66fdb5b1137880f788` |
| Size | 26,610 bytes |
| Architecture | One linear layer (`w0` 6528 x 1, `b0`), applied in numpy, on the frozen tokens of `dinov2_with_registers_small_quantized.onnx` (DINOv2 ViT-S/14 with registers, onnx-community 8-bit export, Apache-2.0; the near-duplicate model, so no second backbone) |
| Licence | PolyForm Noncommercial 1.0.0, like the repo |
| Input | The photo squashed to 224 x 224 (`embeddings.prep`), its 4 quarter turns run as one batch (the 8-bit export quantizes per batch); per turn CLS plus the 16 x 16 patch tokens averaged to a 4 x 4 grid (`imaging.pool_tokens`), 17 x 384 flattened |
| Output | One score per turn; a softmax over the 4 turns (temperature folded into the weights) gives P(turn j is upright), mapped to the API's "turn 90k° clockwise" |

## Training data

The same 50,985-photo list as v1 (`images.csv`, the `orientation-v1` release asset; same seed,
same author split), of which v2 used the first 6,144 training photos (by image id), the first
512 validation photos (temperature) and the full test split. Each training photo was seen once:
one random crop (75-100 % per side), mirror and, on 60 %, the old-print look, at its 4 turns.
Code: `tools/orientation/` (`features.py`, `train_head.py`).

## Accuracy

Test split (the same 2,721 author-disjoint photos as v1, 512 of which chose the head design),
each photo clean and with the
old-print look; its 4 turns are one batch, so all four get the same answer. Top-1: 93.2 % clean,
92.3 % with the old-print look (v1: 90.2 % / 88.4 %; target 95 % / 90 %, clean missed). At the
API's unsure cut (p 0.9) 20 % (clean) to 23 % (old-print look) of photos are flagged unsure and
0.40 % (clean) / 0.55 % (old-print look) get a confident wrong turn (v1: 32-40 % unsure,
0.48 % / 0.37 % wrong and sure). On the 512 untouched test photos (512-1023): 94.0 % / 93.0 %.
Details:
`reports/20261217_0541_orientation-v2/report.md`.

## Limits

- Same as v1: photos with no natural "up" are guesses; trained on modern photos with simulated
  ageing, not on scanned prints.
- On the CPU it costs one DINOv2-S pass per turn: about 0.5 s per photo on an x86 laptop
  (v1: ~20 ms); a Raspberry Pi is untested.
