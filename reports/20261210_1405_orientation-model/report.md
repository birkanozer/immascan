# Orientation model v1: training and held-out accuracy

Model: `orientation-v1.onnx`, MobileNetV3-Small fine-tuned from torchvision's ImageNet weights.
Model card: `models/orientation/MODEL_CARD.md`. Code: `tools/orientation/`.

| | |
|---|---|
| sha256 | `89991849c486286ae058c116bd169419bbca7acca78d997e7f71d1ba2bffc5af` |
| Size | 6,100,160 bytes, fp32, opset 17 |
| Status | Not published. The release asset `orientation-v1/orientation-v1.onnx` needs the maintainer's OK. Until then the image build skips it and the API orients by faces only. |

## Verdict

**The plan's target is missed**: 90.2 % held-out (target 95 %), 88.4 % with the old-print look (target 90 %).
The decision rule was adjusted so that this costs "unsure" flags, not confident wrong turns:
- The four quarter turns are averaged.
- The unsure threshold went up from 0.8 to 0.9.

With those changes about 0.5 % of photos get a confident wrong rotation, and about 30 % (clean) to 38 % (old-print look) are flagged "orientation unsure".

## Data and training

- **Photos:** 50,985 Open Images V7 photos, all CC BY 2.0, `Rotation` 0.0. They are drawn per image-label bucket:
  - people, outdoor and other: 12,000 each
  - landscape: 11,401
  - indoor: 3,688, which is all the pool has
  - 104 were left out because their author field reads like an e-mail address or a path.
- **Split:** by author into 45,841 train, 2,423 validation and 2,721 test photos.
- **Attribution:** `images.csv` (8.6 MB) lists exactly the photos used; it is published with the weights as the release asset `orientation-v1/images.csv.gz`, not committed.
- **Training:** 10 epochs, AdamW with OneCycle (peak 5e-4), batch 128, fp32, on a GTX 1660 Ti. That took about 11 min per epoch; the laptop GPU throttled at 88-89 °C and the CPU was shared with another build.
  - Augmentation: random crop (75-100 % per side), mirror, and an old-print look on 60 % of the samples: black and white, sepia, fade, colour cast, blur, grain, paper border, leftover tilt ±1.5°, JPEG.
  - Best validation result, epoch 9: 0.890 clean, 0.855 with the old-print look (single pass).
- **Discarded attempts:**
  - A first run on 23k photos with peak learning rate 1e-3 reached about 82 % validation by epoch 6 of 30. It was stopped to scale up the data.
  - A MobileNetV3-Large run was GPU-bound at about 45 img/s on the throttling card. It was stopped and is not part of the result.

## Held-out results

The test set is 2,721 photos, each tried at all four turns (10,884 samples per condition). Every number goes through the API's own `imaging.orientation_probs` with onnxruntime on the CPU (`tools/orientation/evaluate.py`). The face vote is `imaging.orient` with YuNet. "Wrong and sure" is the share of all samples that get a wrong rotation without the unsure flag.

| Variant | Clean top-1 | Clean unsure / wrong-and-sure | Old-print top-1 | Old-print unsure / wrong-and-sure |
|---|---|---|---|---|
| Single pass, p ≥ 0.8 (plan's rule) | 88.6 % | 21.0 % / 2.27 % | 85.8 % | 27.0 % / 2.60 % |
| Single pass, p ≥ 0.9 | 88.6 % | 28.2 % / 1.14 % | 85.8 % | 35.6 % / 1.17 % |
| 4-turn average, p ≥ 0.8 | 90.2 % | 23.7 % / 0.99 % | 88.4 % | 30.8 % / 1.25 % |
| **4-turn average, p ≥ 0.9 (shipped)** | **90.2 %** | **31.6 % / 0.48 %** | **88.4 %** | **39.8 % / 0.37 %** |
| 4-turn average, p ≥ 0.95 | 90.2 % | 37.9 % / 0.26 % | 88.4 % | 47.0 % / 0.29 % |
| Shipped + face vote (`orient`) | 89.7 % | 30.2 % / 0.85 % | 88.0 % | 37.9 % / 0.71 % |

- **When the shipped classifier is sure** (p ≥ 0.9), it is right on 99.3 % of the photos, clean or with the old-print look.
- **Face vote:** on these Flickr photos it is clear on only 13.8 % of samples (10.5 % with the old-print look), and right on 93.9 % (92.3 %) of those. That is below the confident classifier, so combining them adds a few confident errors. Two rules were tried and change little:
  - Classifier first, then faces: same unsure and wrong-and-sure rates, 0.5 point better top-1.
  - Treat faces as unsure when the classifier gives their rotation less than 5 %: wrong-and-sure 0.74 % instead of 0.85 %.
  
  The plan's order (faces first) is kept. On real prints, faces are posed and larger than in Flickr crowds; check this on a set of real prints.

## Manual check (real 300 dpi scan, 2 prints)

Both prints were cut and turned correctly: one 180°, one 270°. Faces and the classifier agreed on both, so neither was flagged unsure. Outputs are kept only outside the repo.

## Timings (amd64)

Intel i5-9300H (8 threads), onnxruntime CPU with 2 intra-op threads, on a host with other load (load average 5-20):
- Classifier, 4-turn average: 12-15 ms per photo.
- `orient()` on a 640 px photo: about 90 ms with faces only, about 150 ms with faces and classifier. The difference is larger than the classifier's own time, which points to host load.

arm64 (Raspberry Pi) is untested. Rough estimate: 4 x MobileNetV3-Small at 224 px is about 0.25 GFLOPs, so tens of ms on a Pi 5.

## What would raise accuracy (not done)

- More training on a cooler or bigger GPU. The validation curve was still rising at epoch 9 of 10.
- MobileNetV3-Large or EfficientNet-B0 at 2-4x the cost.
- Scanned old prints in the training data instead of simulated ageing.
- Leaving out photos that have no natural "up" (top-down food, textures). They make up much of the error and may be rare among family prints.
