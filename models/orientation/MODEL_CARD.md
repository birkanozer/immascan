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
