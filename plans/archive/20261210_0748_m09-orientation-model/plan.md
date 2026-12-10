# m09-orientation-model — plan

Outcome: photos without faces get a confident orientation too: a small CNN classifier
(0/90/180/270) trained by us on CC-BY images, shipped as ONNX, combined with the face vote.
Estimate: ~4 h (3 tasks). Actual: (filled at release).

Inputs: research `reports/20261209_2057_research-imaging/report.md` §2 (no permissive
orientation model exists; train MobileNet on CC-BY data), m02 orientation code (YuNet vote,
`orientation_unsure`), ADR 0007.

## Rulings
- Data: Open Images V7 images whose licence is CC BY 2.0 (licence and author per image from the
  official metadata CSV); a few thousand images, balanced indoor/outdoor/people/landscape; plus
  synthetic "old photo" degradations (fade, grain, border, sepia, scan blur) at train time.
  The image list (ids, URLs, licences, authors) is committed as a CSV under `models/orientation/`
  for attribution; the images themselves are never committed.
- Model: MobileNetV3-Small (torchvision, BSD-3), 224 px, 4 classes, trained on this host's GPU
  (GTX 1660 Ti) with PyTorch; export ONNX (opset 17), int8 or fp16 only if accuracy holds.
  Training code lives in `tools/orientation/` (dev only, not in the image; torch is a dev-only
  dependency group, not part of the api package).
- Weights: published as a GitHub release asset of this repo (`orientation-v1.onnx`), fetched at
  image build time with sha256 (same weights stage as SFace/MI-GAN) and by
  `scripts/dev_models.sh`; licence of the model: repo licence (PolyForm NC), training data
  attribution in the CSV + MODEL_CARD.md.
- Decision rule: face vote when faces are clear; otherwise the classifier; `orientation_unsure`
  when the classifier's top probability < 0.8 or the two disagree strongly. Accuracy on a held-out
  set reported in `reports/<STAMP>_orientation-model/report.md`.
- If the release-asset upload needs the user's GitHub permission (outward-facing), ask at that
  point; until then the model file stays local in ~/.cache/immascan/models.

## Tasks
- t01 dataset + training: fetch metadata CSV, select CC-BY images, download to a local cache
  outside the repo, train/val/test split, training script with augmentations, report accuracy
  (target ≥ 95 % on held-out, ≥ 90 % on synthetic-degraded).
- t02 integration: ONNX inference in the orientation job (CPU, onnxruntime), combined decision
  rule, tests (synthetic + public-domain), timings on x86.
- t03 shipping: weights stage + dev_models.sh entry (sha256), MODEL_CARD.md, attribution CSV,
  report, docs/README model table.
