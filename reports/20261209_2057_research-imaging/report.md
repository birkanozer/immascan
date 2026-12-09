# ImmaScan: imaging pipeline research (CPU-only, linux/amd64 + linux/arm64)

Researched 2026-12-09. Target reference machine: Raspberry Pi 5 (Cortex-A76 x4 @ 2.4 GHz, 4 GB).

**About the timings.** Numbers marked *(sourced)* come from a primary source. Numbers marked *(est.)* are my
estimates from operation counts and pixel counts, using the sourced Pi 4 figures and the rule of thumb that a Pi 5 is
about 2-3x faster per core than a Pi 4. Benchmark them on real hardware before you promise them in the UI.

**About the licences.** A repo's licence is not the licence of its weights. Each model below is classified separately.

---

## 0. Recommended pipeline (summary)

| Stage | Default (ships in image) | Optional plugin | Pi 5 cost per page / photo |
|---|---|---|---|
| Ingest | pyvips (libvips, LGPL) streaming load. Build a ~100 dpi preview with shrink-on-load | - | 2-6 s per 1200 dpi A4 page, mostly I/O *(est.)* |
| 1. Detect + split | Classical OpenCV on the preview: Lab background model + gradient/shadow edges -> mask -> contours -> minAreaRect. Gutter splitting for touching prints. Manual corner editor in the UI is always available | MobileSAM ONNX (Apache-2.0 code, MIT ONNX export) as a "hard page" fallback | <0.5 s per page *(est.)*. MobileSAM ~1-3 s *(est.)* |
| 2a. Deskew | Angle from minAreaRect, refined by Hough on the photo edge band. Rotate the full-res crop once | - | ~0.5-1 s per 35 Mpx photo *(est.)* |
| 2b. Orientation 0/90/180/270 | YuNet face detector (MIT, ~230 KB *(est.)*) run on 4 rotations, then vote. If no face, keep 0° and flag "unsure" in the UI | Duarte Barbosa EfficientNetV2 ONNX (80 MB; repo MIT, **weights licence unstated**). User downloads it | YuNet ~0.2-0.5 s *(est.)*. EffNetV2 ~0.5-1.5 s *(est.)* |
| 3. Colour restore | Classical: robust per-channel percentile stretch (black/white point), then gray-world/white-patch neutralisation, then a gentle LAB auto-levels and optional CLAHE on L only. Statistics on a downsampled copy, applied as a 16-bit LUT | none recommended (see 3.4) | ~1-2 s per photo *(est.)* |
| 4. Dust/scratch | Opt-in. Detection: white/black top-hat + median-difference on luminance, area/shape filter, mask preview in the UI. Inpaint: `cv2.inpaint` Telea | MI-GAN ONNX (MIT code + MIT weights, 28-30 MB) for larger defects. LaMa ONNX (Apache-2.0, 208 MB) as the heavier option | Telea 1-5 s per photo *(est.)*. MI-GAN <1-2 s per 512 patch *(est.)*. LaMa 5-15 s per 512 patch *(est.)* |
| 5. Duplicates | imagehash pHash + dHash on an orientation-normalised, equalised grayscale thumbnail. Hamming <=6 means duplicate, 7-12 means "review". Never auto-delete | DINOv2 ViT-S/14 or SigLIP2-B/16 embeddings (both Apache-2.0). Threshold tuned per model (Immich uses cosine distance 0.01 for SigLIP2) | hash ~20-50 ms per photo. Embedding 0.3-3 s *(est.)* |

Process **one page at a time** on a 4 GB Pi. Detect on the preview, crop each photo from full resolution with pyvips,
then process each crop at full resolution, one at a time.

---

## 1. Multi-photo detection and splitting

### Recommendation: classical OpenCV on a low-res preview, with a manual-correction UI

Work at about 75-150 dpi. At 1200 dpi a scan is shrunk 8-16x; a 100 dpi A4 preview is about 830x1170 px. Detect
there, then scale the rotated rectangles back to full resolution.

1. **Background model.** Do not assume pure white. Sample a 2-5 mm margin strip at the page border, which is almost
   always the lid. Take the median and the MAD (median absolute deviation) in Lab. Scanner lids range from
   white to gray, are sometimes slightly blue or yellow, and are often non-uniform. If the lid is non-uniform, also fit
   a low-order background surface with a large median blur or morphological opening.
2. **Foreground evidence.** Combine three signals:
   - ΔE distance from the background colour, thresholded at k·MAD or with Otsu on the ΔE map;
   - chroma/saturation, since most prints carry chroma and lids do not;
   - gradient magnitude from Sobel/Canny on L.
3. **White-bordered prints on a white lid** are the hard case. ΔE alone fails. What works:
   - Prints are about 0.2-0.3 mm thick, and a one-sided CCD lamp casts a **thin shadow line** along one or two edges.
     The gradient/Canny channel picks it up. Close the gaps morphologically to get the outline.
   - The border paper and the lid differ slightly in texture and sheen. Local standard deviation (a texture map) is a
     useful extra channel. ScanSplitter's v3/v5 detectors use colour-independent "texture and frame passes" for
     exactly this reason.
   - **Best fix: the user puts a black sheet or cloth over the prints instead of the lid.** Say so in the UI and docs.
     It turns detection into a trivial threshold and also removes see-through from the lid.
4. **Mask to regions.** Morphological close, then fill holes, then `findContours(RETR_EXTERNAL)`. Filter by area
   (for example at least 1.5 x 1.5 inch at scan dpi), then `minAreaRect`. Quality checks:
   - rectangularity, contour area / rect area > 0.85;
   - aspect ratio within 0.2-5.
   Snap each side to the strongest nearby long edge with a Hough line on the edge band, which gives sub-degree angles.
5. **Touching or overlapping prints.**
   - If a region fails rectangularity, or its area is about 2x the median of the others, run a distance transform plus
     watershed. Alternatively, look for a straight "gutter" line, a long Hough line with low gradient on one side, and
     split along it.
   - Truly overlapping prints cannot be separated reliably. Flag them and fall back to the manual editor.
   - ScanSplitter v3 does "separate touching prints at narrow gutters, snap boxes to long edges". It is a good design
     reference, but it is GPL (see below).
6. **Manual editor.** It is always needed: draggable 4-corner quads per photo plus add/delete. No automatic method
   is 100% reliable, and Photoshop's "Crop and Straighten" is not either.

**CPU:** all of this runs on a ~1 Mpx preview. Expect <0.3-0.5 s per page on a Pi 5 *(est.)*. The real cost is
decoding the full-res scan (I/O plus TIFF decode) and the final crop/rotate per photo (see §6).

### Learned alternatives

- **MobileSAM** ([ChaoningZhang/MobileSAM](https://github.com/ChaoningZhang/MobileSAM)): repo is **Apache-2.0**; the
  [Acly/MobileSAM](https://huggingface.co/Acly/MobileSAM) ONNX export is tagged **MIT**. Training data is SA-1B, a
  dataset under Meta's research licence, but the released model licence is Apache. That is the usual soft
  dataset-provenance risk, not a licence blocker. Use it as a box-prompted refiner when the classical result fails the
  quality checks. ScanSplitter v4/v5/v7 use it exactly this way. Cost is about 1-3 s per page on a Pi 5 *(est.,
  TinyViT encoder at 1024²)*.
- **SAM** ([facebookresearch/segment-anything](https://github.com/facebookresearch/segment-anything)) is Apache-2.0
  but far too heavy for a Pi.
- **FastSAM** ([CASIA-IVA-Lab/FastSAM](https://github.com/CASIA-IVA-Lab/FastSAM)) and **YOLO/Ultralytics**
  ([ultralytics](https://github.com/ultralytics/ultralytics)) are **AGPL-3.0. Avoid** unless ImmaScan is AGPL.
- **Vision LLM** (ScanSplitter's OpenRouter mode) sends private family photos off-box. It is out of scope for
  self-hosted use.

### Existing open-source tools (reference, not dependencies)

| Project | Licence | Notes |
|---|---|---|
| [Madnex/ScanSplitter](https://github.com/Madnex/ScanSplitter) | **GPL-3.0** | The most complete and most active (pushed 2026-12). FastAPI + React. Classical v3 detector (Lab paper/platen model, gutter split, edge snap), MobileSAM v4/v5/v7, EfficientNetV2 orientation ONNX. **Closest prior art to ImmaScan. Reading it for ideas is fine; copying code makes ImmaScan GPL.** |
| [msaavedra/autocrop](https://github.com/msaavedra/autocrop) | **GPL-3.0** | Pillow + NumPy, deskew. Small. |
| [bebaek/photodetector](https://github.com/bebaek/photodetector) | MIT | OpenCV split + tilt + trim. Tiny and stale (2021). Permissive, so code can be borrowed. |
| [alexhorn/autocrop](https://github.com/alexhorn/autocrop) | BSD-3-Clause | Stale (2019). Permissive. |
| [pklaus/cropMultipleScannedImages](https://github.com/pklaus/cropMultipleScannedImages) | GPL-3.0 | 2012. |
| [dmig/gimp-scan-cutter](https://github.com/dmig/gimp-scan-cutter) | GPL-3.0 | GIMP plugin. |
| [guidanoli/scanned-photos-extractor](https://github.com/guidanoli/scanned-photos-extractor) | GPL-3.0 | |
| moomindc/PythonMitosis | **no licence** | No rights granted. Do not reuse. |
| Scanned Image Extractor ([SourceForge](https://sourceforge.net/projects/scannedimageextractor/)) | GPL-3.0 | C++/Qt desktop app, stale. |
| Fred Weinhaus `multicrop2` ([site](http://www.fmwconcepts.com/imagemagick/multicrop2/index.php)) | **Non-commercial only. Redistribution and ports need permission** | Floodfill background from a seed, then connected components, then deskew/unrotate. Requires well-separated prints. **Do not port.** |

### Risks

- White-on-white with no shadow (lid pressed flat, LED CIS scanners with even lighting) can be undetectable.
  Mitigations: the black-backing advice, the manual editor, and the optional MobileSAM fallback.
- Prints with deckled (wavy) or rounded edges have a lower rectangularity score. Loosen the threshold, or fit
  minAreaRect to the convex hull.
- Torn or irregular prints and photo-album pages need different logic. ScanSplitter has a separate "album" mode.

---

## 2. Deskew and orientation

### 2a. Deskew (small angles)

**Recommendation:** use the angle from the detection stage. `minAreaRect` on the contour, refined with a Hough or
least-squares line fit on the 4 edge bands, gives the print's own angle, which is what matters. Then do one
`cv2.warpAffine` (or `pyvips.Image.rotate` / `affine`) at full resolution with bicubic/Lanczos interpolation. Use a
small inward trim (0.3-1 mm) to remove edge shadows and lid slivers. Ignore angles under about 0.1°: resampling costs
sharpness for no visible gain.

For borderless photos with no clean edge, content-based deskew (horizon or vertical-line Hough voting) is unreliable.
Skip it, and let the user nudge the angle (±0.1° steps) in the editor.

**CPU:** warpAffine on a 35 Mpx (6x4" @1200 dpi) 8-bit RGB crop takes about 0.3-1 s on a Pi 5 *(est.)*; 16-bit takes
about 2x that.

### 2b. Orientation (0/90/180/270), no EXIF, no text

**Recommended default: face vote with YuNet**
([opencv_zoo/face_detection_yunet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet)).

- **MIT** licence (model folder LICENSE, © Shiqi Yu). Model is a few hundred KB *(est.; stored via Git LFS, size not checked)*.
- Runs via `cv2.FaceDetectorYN`, so no extra runtime is needed.
- *(sourced)* Pi 4B: about 6.2 ms at 160x120 input (opencv_zoo benchmark README).

**Method:**
1. Downscale the photo to about 640 px on the long side.
2. Run YuNet on all 4 rotations.
3. Score each rotation as Σ(confidence × face area).
4. Pick the rotation with the highest score if it beats the runner-up by a margin.

YuNet is trained on upright (WIDER Face) faces, so it should fire much less on rotated faces *(untested: verify on a sample set before relying on it)*. It is good at
faces from about 10 to 300 px. Detected faces can also be reused later, for example for a "people" filter.

**Cost:** about 0.1-0.5 s per photo on a Pi 5 *(est.: 640x480 is about 16x the pixels of 160x120, so roughly 100 ms on
a Pi 4 and 40 ms on a Pi 5 per pass, times 4 passes)*.

**Gaps:** landscapes, objects, and backs of heads. In those cases mark the photo "orientation unsure" in the UI. Most
prints on a flatbed are placed upright or at 90°, so default to 0° and let a one-key rotate fix the rest.

**Learned classifiers (optional plugins):**

| Model | Licence status | Notes |
|---|---|---|
| [duartebarbosadev/deep-image-orientation-detection](https://github.com/duartebarbosadev/deep-image-orientation-detection) | Repo **MIT**. The **weights licence is not stated**. Training data is COCO (Flickr images under mixed CC licences, some NC), a Kaggle "AI-generated vs real" set (unknown licence), TextOCR and personal photos. The backbone is ImageNet-pretrained EfficientNetV2 from PyTorch | `orientation_model_v2_0.9882.onnx`, 80.6 MB, 98.82% val accuracy *(sourced)*. ScanSplitter uses it. **Classify as user-downloaded optional** until the author confirms the weights licence. Pi 5 cost about 0.5-1.5 s per photo *(est.: EffNetV2-S class, ~8 GFLOPs at 384²)*. |
| [ternaus/check_orientation](https://github.com/ternaus/check_orientation) | Repo Apache-2.0, **but** fine-tuned from `swsl_resnext50_32x4d`, whose weights are **CC-BY-NC 4.0** ([semi-supervised-ImageNet1K-models](https://github.com/facebookresearch/semi-supervised-ImageNet1K-models)) | **Red flag: derivative of NC weights.** 91.3% val accuracy. Do not ship. |
| [d4nst/RotNet](https://github.com/d4nst/RotNet), [pidahbus/deep-image-orientation-angle-detection](https://github.com/pidahbus/deep-image-orientation-angle-detection) | MIT repos | Older Keras code; check each weights licence before use. |
| CLIP-style zero-shot ("upright photo" vs rotated) with SigLIP2/DINOv2 (Apache-2.0) | Permissive | Works only moderately. Worth it only if the embedding model is already loaded for dedupe. |
| **Train our own** | Clean | Rotation labels are free (self-supervised). Fine-tune MobileNetV3/EfficientNet-B0 from torchvision on CC0/CC-BY images (for example the Open Images CC-BY subset) plus synthetic aged-print augmentation. A medium-sized one-off job that gives a clean, shippable ~5-20 MB ONNX model, about 30-100 ms on a Pi 5 *(est.)*. **Best long-term option.** |

**Also avoid:** InsightFace detectors and recognisers (SCRFD, RetinaFace, ArcFace). The code is MIT, but the
pretrained models are, as I recall, non-commercial research only *(not re-read)*.

**Risks:** without faces or a learned model, orientation errors will be frequent. Make rotation a one-click fix and
batch-applicable.

---

## 3. Colour restoration (faded, yellowed, red-shifted prints)

### Background

Chromogenic prints from the 1950s-80s fade dye by dye. Cyan and yellow fade faster, leaving a magenta/red cast. The
paper base yellows, and the highlights take a yellow/brown stain.

The commercial references are proprietary: Kodak/ASF "Digital ROC", VueScan "Restore fading", Epson "Color
Restoration". The old patents on this, for example US 5,796,874 (1996, Woolfe, a 3x3 restoration matrix for
Ektacolor) and US 7,272,266 (sub-image channel equalisation), describe the textbook ideas and appear expired by age.
Use generic, well-known operations rather than copying a patent claim.

### Recommendation: classical, deterministic, adjustable

Compute statistics on a downsampled copy (about 1-2 Mpx), excluding the white border and the scan's black or lid
margins. Apply the result as a per-channel LUT, or a LUT plus a 3x3 matrix, to the full-res 16-bit data.

1. **Per-channel robust black/white point stretch.** Map the 0.1-0.5th and 99.5-99.9th percentiles of each channel
   to 0 and max. This is the single most effective "un-fade" step and it removes most of the cast. Clip the gain
   (for example ≤3x) to avoid noise blow-up on badly faded channels.
2. **Neutral balance.** Gray-world (channel means equal), white-patch (top percentile), or better a "gray-edge" or
   shades-of-gray (Minkowski p≈6) estimate. Apply it as a von Kries diagonal gain in linear RGB.
   - `opencv-contrib` `cv2.xphoto` already provides `createSimpleWB`, `createGrayworldWB` and
     `createLearningBasedWB` (Apache-2.0). `LearningBasedWB` ships a small built-in model trained on Gehler-Shi; its
     licence follows OpenCV (Apache-2.0). Check whether you need that model or whether the simpler ones suffice.
3. **Per-channel gamma equalisation.** Faded channels also change midtone, not just range. Choose per-channel gamma
   so the channel medians (or the means of the most neutral pixels) match. This is the "power function on the
   outer channels" idea and fixes residual midtone casts.
4. **LAB auto-levels.** Stretch L to the percentiles and recentre a/b of near-neutral pixels to 0 (neutral-pixel
   mask: low chroma, mid L).
5. **Optional local contrast:** CLAHE on L only, with a low clip limit (1.5-2.0) and tiles of about 8x8 per photo.
   Never apply it per RGB channel, which causes colour shifts.
6. **Optional saturation restore:** a modest chroma boost in LCh (+10-30%). Faded prints lose saturation even after
   the cast is fixed.

Expose the result as 3 presets (Off / Gentle / Strong) with sliders. Always store the untouched master next to the
corrected one.

**Retinex / MSRCR:** good at lifting shadows and dynamic range, but it tends to grey out colours, produce halos and
need tuning. Its large Gaussian blurs on 35 Mpx floats cost about 5-15 s on a Pi 5 *(est.)*. If wanted, run the
illumination estimate at reduced resolution and upsample the gain map, which costs about 1 s. Offer it as an
"Enhance shadows" toggle, not as the default.

**CPU:** percentile stats on 1-2 Mpx take <0.1 s. A LUT on 35 Mpx 16-bit RGB takes about 0.3-1 s. CLAHE on L takes
about 0.5 s. Total about 1-2 s per photo *(est.)*.

### Learned options

**Microsoft "Bringing Old Photos Back to Life" (BOPBTL)**
([repo](https://github.com/microsoft/Bringing-Old-Photos-Back-to-Life)):

- **Licences.** Code and pretrained models are **MIT** (README). The weights live on GitHub Releases.
- **Dependency red flag.** The face-enhancement stage needs dlib's `shape_predictor_68_face_landmarks.dat`. The
  [dlib-models README](https://github.com/davisking/dlib-models) says it is trained on iBUG 300-W, whose licence
  "excludes commercial use", so it "can't be used in a commercial product". **That file can only be a user-downloaded
  optional part.**
- **Fit.**
  - It is PyTorch only, with no ONNX export, plus Sync-BatchNorm vendoring.
  - It is "mainly for research purpose and we have not yet optimized the running performance".
  - It was trained at 256x256 and "may not work ideally for arbitrary resolution".
  - The [paper abstract](https://arxiv.org/abs/2004.09484) lists structured defects (scratches, dust spots) and
    unstructured ones (noise, blur). Dye-fade colour correction is **not a stated target** (whether its synthetic
    training includes colour fading was not checked). Either way it works at 256 px and hallucinates detail, which is
    unwanted for archival masters.
- **CPU.** About 41-66 s per image on a T4 GPU (Replicate) *(sourced)*. Expect minutes per image on a Pi 5 CPU, plus
  >2 GB RAM *(est.)*.
- **Verdict:** at most an optional "creative restore" plugin with a separate image. Not part of the core pipeline.

No permissively licensed, CPU-friendly learned **fade-correction** model was found. Most "old photo restoration"
models are BOPBTL derivatives, face restorers (GFPGAN and CodeFormer, the latter under an NC-style S-Lab licence; not
re-verified here), or colourisers, which are out of scope.

### Risks

- An over-aggressive stretch makes intentional sepia or B&W prints look wrong. Detect near-monochrome prints (low
  chroma variance after the stretch) and switch to a "monochrome mode": remove the cast to neutral, or preserve sepia
  if the user chooses it.
- Percentiles taken over a white border bias the white point. Detect the border and exclude it from the stats.
- Silvering or bronzing in shadows produces odd channel statistics. Clip the gains.

---

## 4. Dust and scratch removal

### Recommendation: opt-in, conservative, with a mask preview

A flatbed has no infrared channel, so ICE-style detection of dust is impossible. Every detector will also hit real
detail such as catch-lights, stars, text and textured fabric. Keep it **off by default**, show a red-overlay mask
preview, and let the user brush the mask.

**Detection**, on luminance at full res or 600 dpi:

- **Dust specks.** On prints, dust is mostly **dark** (fibres or specks on the glass), with some light spots
  (emulsion pits). Use a black top-hat for dark specks and a white top-hat for bright ones, with an elliptical kernel
  about 2-3x the maximum speck size (for example 7-15 px at 600 dpi). Equivalently, use |I − median(I, k)| > T, with
  T adaptive to local noise (MAD in a window).
- **Hairs and scratches.** Use oriented line filters: morphological opening with line kernels at 8-12 angles, or a
  Frangi/ridge filter from scikit-image (BSD-3).
- **Shape and area filter on connected components.** Keep small specks (area < A_max) and thin elongated components
  (high eccentricity or low solidity). Reject components that overlap strong edges, which avoids eating eyelashes and
  outlines.
- Dilate the final mask by 1-2 px.

**Inpainting**

- **Default: `cv2.inpaint(..., cv2.INPAINT_TELEA)`** (Apache-2.0, built into OpenCV). It is ideal for thin or small
  defects (≤10-15 px wide); the cost scales with masked pixels × radius.
  - Process in tiles around each defect's bounding box, not across the whole 35 Mpx image.
  - About 1-5 s per photo with hundreds of specks *(est.)*.
  - `INPAINT_NS` is similar.
  - `cv2.xphoto.inpaint` FSR_FAST/FSR_BEST gives better texture but is much slower.
- **Larger tears or missing corners:**
  - **MI-GAN** ([Picsart-AI-Research/MI-GAN](https://github.com/Picsart-AI-Research/MI-GAN)): code **MIT** and
    LICENSE-WEIGHTS **MIT** (verified). There is a ready ONNX pipeline,
    [`migan_pipeline_v2.onnx`](https://huggingface.co/andraniksargsyan/migan) (28.1 MB, HF tag MIT), which takes a
    uint8 image and mask and does the crop, 512 resize and blend itself. It is designed for mobile, so expect well
    under 2 s per defect patch on a Pi 5 *(est.)*. **Best permissive learned option. Could even ship in the image.**
  - **LaMa** ([advimman/lama](https://github.com/advimman/lama), repo **Apache-2.0**;
    [Carve/LaMa-ONNX](https://huggingface.co/Carve/LaMa-ONNX), **Apache-2.0**, `lama_fp32.onnx` 208 MB, fixed
    512x512, opset 17) is the higher-quality option but heavier. A third-party code comment says "~1 s on CPU" at 512²
    on unnamed x86 hardware *(unverified)*. Expect about 5-15 s per 512 patch on a Pi 5 *(est.)*, plus about 1 GB of
    RAM while running *(est.)*. It was trained on Places2, whose dataset terms are, as I recall, research/non-commercial *(not re-checked)*, but the
    released weights are Apache. That is a soft provenance risk, and IOPaint and many products ship LaMa. Offer it as an
    optional download.
  - Learned inpainters work at 512² on a downscaled crop around the defect. For high-res archival output, upscale
    only the inpainted region and blend it back. Never run them across the whole photo.
- **BOPBTL scratch-detection U-Net** (MIT): trained at 256 px on the authors' private data. PyTorch only. Not worth it.

### Risks

- False positives destroy real detail, which is the main risk. Mitigate with opt-in, the mask preview, and
  conservative thresholds tuned per dpi.
- Fine-art paper texture (silk/lustre "pebble" finish) triggers top-hat detectors at 1200 dpi. Detect at 300-600 dpi
  and upscale the mask.
- Dust on the scanner glass repeats in the same page position across scans. A future refinement is to accumulate a
  per-session "glass dust map".

---

## 5. Duplicate and near-duplicate detection

### Recommendation

[imagehash](https://github.com/JohannesBuchner/imagehash) (**BSD-2-Clause**, pure Python, pulls NumPy, SciPy,
PyWavelets and Pillow).

1. Normalise **after** orientation correction and before colour restoration (or on equalised grayscale): about
   256 px, grayscale, histogram-equalised, centre crop of about 90% to drop borders.
2. Store `phash` (64-bit DCT) and `dhash` (64-bit) as integers in the DB.
3. Candidate search: brute-force popcount over all photos. Even 100k photos is milliseconds in NumPy. Alternatively
   use a BK-tree.
4. Thresholds (Hamming of 64 bits, starting points to tune on real rescans):
   - **≤ 6** on pHash, with dHash agreeing (≤ 10): "duplicate";
   - **7-12**: "possible duplicate, review";
   - **> 12**: different.
   Rescans of the same print at a different dpi or slightly different crop are expected to land around 0-8 *(untested)*.
5. **pHash is not rotation-invariant**, and only weakly crop-invariant. Either dedupe after orientation is fixed, or
   store hashes of all 4 rotations (or compare the query against 4 rotations).
6. Never auto-delete. Show side-by-side and let the user keep the better scan (higher dpi, sharper).

**CPU:** about 10-50 ms per photo, dominated by the resize. Reuse the preview.

### Embedding-based (optional, more robust to crop, colour and rotation edits)

| Model | Licence (verified) | Notes |
|---|---|---|
| DINOv2 ViT-S/14 ([repo](https://github.com/facebookresearch/dinov2), [HF](https://huggingface.co/facebook/dinov2-small)) | **Apache-2.0** for code **and weights** (README) | 21M params. Good instance-level similarity. About 0.3-0.8 s per photo at 224² on a Pi 5 *(est.)*. ONNX export is simple. |
| SigLIP2 ViT-B/16 ([HF](https://huggingface.co/google/siglip2-base-patch16-224)) | **Apache-2.0** | Immich's current default CLIP model (`ViT-B-16-SigLIP2__webli`). Also enables text search ("beach", "wedding"). About 1-3 s per photo *(est.)*. Immich's default duplicate threshold for *its* model is **cosine distance maxDistance = 0.01** ([config docs](https://github.com/immich-app/immich/blob/main/docs/docs/install/config-file.md)); one user reports that 0.05 gives too many merely similar matches. This is a starting point, not a rescan threshold. Embedding thresholds must be tuned per model on real rescans. |
| SSCD copy detection ([repo](https://github.com/facebookresearch/sscd-copy-detection)) | Code MIT. **Weights licence not separately stated.** Repo archived | Purpose-built for copy detection (cosine > 0.75 gives ~90% precision on DISC). TorchScript, ResNet50. Treat as optional until the weights terms are clear. |
| Apple MobileCLIP ([repo](https://github.com/apple/ml-mobileclip)) | GitHub reports NOASSERTION (custom Apple licence) | Not evaluated. Avoid unless the licence is read. |

### Risks

- False merges of different photos from the same session (same people, same backdrop, burst-like shots). Mitigate
  with review-only output and stricter thresholds.
- Rotation: hash after orientation or hash 4 rotations. Heavy re-cropping defeats pHash; embeddings handle it better.
- Colour restoration changes hashes slightly. Always hash the same normalised representation.

Practical approach: pHash in the core. An embedding model only if ImmaScan also wants semantic search. In that case use
SigLIP2 for both, and use DINOv2 if you only want similarity.

---

## 6. Runtime, packaging and memory

### Wheels (PyPI, checked 2026-12-09)

| Package | Version | Licence | linux/aarch64 | Notes |
|---|---|---|---|---|
| onnxruntime | 1.32.0 | MIT | `manylinux_2_28_aarch64`, cp311-cp314 | **No musllinux wheels**, so use a glibc base image (Debian bookworm/trixie slim, glibc ≥ 2.28), **not Alpine**. Has macOS arm64 too. |
| opencv-python-headless | 5.1.0.95 | Apache-2.0 (+ **bundled FFmpeg, LGPL-2.1**, per the opencv-python README) | manylinux2014 + 2_28 aarch64 (abi3) | **OpenCV 5.x is current.** Note the opencv_zoo remark that OpenCV 5's ONNX-Runtime DNN engine needs dynamic-shape models (use `face_detection_yunet_2026may.onnx`). |
| opencv-contrib-python-headless | 5.1.0.95 | Apache-2.0 | yes | Needed for `cv2.xphoto` (white balance, FSR inpaint). Install **instead of**, not alongside, the plain headless package. |
| pillow | 13.0.0 | MIT-CMU (HPND) | yes (glibc + musl) | |
| numpy | 2.5.5 | BSD-3 (+ others) | yes | |
| scikit-image | 0.26.0 | BSD-3 | yes | Ridge filters, morphology. Optional. |
| pyvips-binary | 8.18.8 | **LGPL-3.0-or-later** (bundled libvips + deps) | manylinux_2_28 + musllinux aarch64 | Or `apt install libvips42` + `pyvips` (MIT binding, libvips LGPL-2.1+). LGPL as a shared library in a container is fine for redistribution. Keep it dynamically linked and provide the source/notice. |
| imagehash | 4.3.2 | BSD-2 | pure Python (py3-none-any) | |
| tifffile | 2026.11.26 | BSD-3 | pure Python | Optional, for 16-bit/multi-page TIFF metadata. |

Docker: build one multi-arch image (`docker buildx --platform linux/amd64,linux/arm64`) on `python:3.12-slim-bookworm`
or `-trixie`. All of the above install from wheels; no compiler is needed. Apple Silicon under Docker Desktop runs
the linux/arm64 image natively. Do not rely on CoreML/Metal, since they are not available inside the container.

ONNX Runtime settings: set `intra_op_num_threads=4` on a Pi 5, sequential execution, and
`graph_optimization_level=ORT_ENABLE_ALL`. Cache sessions; load models lazily so a Pi that never uses LaMa never
spends 1 GB on it.

### Memory arithmetic (1200 dpi)

| Image | Pixels | 8-bit RGB | 16-bit RGB | float32 RGB |
|---|---|---|---|---|
| A4 page 8.27x11.69" -> 9921x14031 | 139.2 Mpx | **418 MB** | **835 MB** | **1.67 GB** |
| US Letter-ish bed 8.5x11.7" -> 10200x14040 | 143.2 Mpx | 430 MB | 859 MB | 1.72 GB |
| One 6x4" print -> 7200x4800 | 34.6 Mpx | 104 MB | 207 MB | 415 MB |
| 100 dpi page preview -> 827x1169 | 0.97 Mpx | 2.9 MB | - | - |

- A single float32 full-page copy is 1.67 GB. Two temporaries (for example NumPy `a*b+c`) exceed the RAM of a 4 GB Pi.
  **Never materialise the full page in NumPy at full res, and never in float.**
- **Pillow limits** (verified in Pillow `main` `Image.py`: `int(1024*1024*1024 // 4 // 3)`): `Image.MAX_IMAGE_PIXELS` defaults to 89,478,485 px. Above it Pillow emits
  `DecompressionBombWarning`; above 2x (178,956,970 px) it raises `DecompressionBombError`. A 1200 dpi A4 page
  (139 Mpx) therefore **warns**, and a 1600+ dpi page **fails**. Set the limit explicitly, for example to about 250 Mpx,
  and validate the upload size (this is a trust boundary: a crafted TIFF can still bomb). Pillow also decodes the
  whole TIFF into memory, and `draft()`/`reduce()` are cheap only for JPEG.
- **pyvips** streams. Use `pyvips.Image.thumbnail(path, 1200)` or `new_from_file(access="sequential")` + `resize` for
  the preview, at roughly constant ~100-200 MB memory. Then `crop(x, y, w, h)` per detected photo (bounding box of the
  rotated rect plus margin), rotate/affine in vips, or hand the ~100-200 MB crop to NumPy/OpenCV with
  `numpy(); cv2.warpAffine`. Set `VIPS_CONCURRENCY=2-4` and `vips_cache_set_max_mem` low (for example 100 MB) on a Pi.
- **Budget on a 4 GB Pi 5:** OS + app + Python about 400-600 MB, plus one page in vips (streaming) about 200 MB, plus
  one photo crop at 16-bit with 2-3 working copies about 0.6-1.2 GB, plus optional ONNX models (YuNet ~0, MI-GAN about
  150-300 MB working, LaMa about 1 GB working).
  - **Run one job worker** on 4 GB: one page at a time, photos sequentially.
  - Allow 2 workers on 8 GB.
  - Use a 1-2 GB zram/swap as a safety net.
  - Set the container `mem_limit` to about 3 GB so the OOM killer hits the worker, not the host.
- **pyvips caveat:** constant memory holds for sequential access. Random-access `crop()` on a strip-organised
  (non-tiled) TIFF may make libvips decode and cache the whole page in RAM or a temp file (about 420-840 MB). Do the
  crops in one top-to-bottom pass, or convert the upload once to a tiled TIFF/`.v` file on disk. *(Untested.)*
- Store masters as 16-bit TIFF (deflate/LZW) per photo and derivatives as JPEG/WebP. 16-bit matters for colour
  restoration headroom.

### Pi 5 time budget per 1200 dpi page with 4 prints (rough, *est.*)

| Step | Time |
|---|---|
| Decode + preview | 2-6 s (SD card slower, NVMe faster) |
| Detect | <0.5 s |
| Per photo: crop + deskew | 1-2 s |
| Per photo: orientation | 0.2-0.5 s |
| Per photo: colour | 1-2 s |
| Per photo: dust (opt-in) | 2-5 s |
| Per photo: hash | <0.1 s |
| Per photo: 16-bit TIFF write | 1-3 s |
| **Total** | **about 20-45 s per page** without learned inpainting |

At 600 dpi the totals are about 4x lower. An x86 desktop is roughly 3-6x faster than a Pi 5.

---

## 7. Licence red flags (consolidated)

1. **GPL-3.0 tools** (ScanSplitter, msaavedra/autocrop, cropMultipleScannedImages, gimp-scan-cutter, Scanned Image
   Extractor): reference only. Copying code makes ImmaScan GPL-3.0.
2. **Fred Weinhaus multicrop/multicrop2:** non-commercial only, and no redistribution or ports without permission.
3. **PythonMitosis:** no licence, so no rights granted.
4. **ternaus/check_orientation:** fine-tuned from CC-BY-NC-4.0 SWSL weights. Do not ship.
5. **dlib `shape_predictor_68_face_landmarks.dat`** (needed by BOPBTL face stage): commercial use excluded (iBUG
   300-W). User download only.
6. **Ultralytics YOLO and FastSAM:** AGPL-3.0.
7. **Orientation EfficientNetV2 weights** (duartebarbosadev): weights licence unstated, training data has mixed or NC
   licences. User download only, or ask the author.
8. **SSCD weights:** licence not stated separately. Optional only.
9. **Soft dataset-provenance risks** on otherwise permissive weights: LaMa and MI-GAN (Places2), MobileSAM (SA-1B),
   DINOv2/SigLIP2 (web data). This is common industry practice. Document it.
10. **pyvips-binary/libvips:** LGPL. Fine when dynamically linked in a container; include the licence notice.

**Clean to ship in the image:** OpenCV (+ contrib) Apache-2.0, ONNX Runtime MIT, NumPy BSD, Pillow MIT-CMU, imagehash
BSD-2, scikit-image BSD-3, YuNet MIT, MI-GAN MIT (code + weights), and optionally LaMa (Apache-2.0), DINOv2
(Apache-2.0), SigLIP2 (Apache-2.0) and MobileSAM (Apache-2.0 / MIT ONNX).

---

## 8. Not verified (do before committing)

- **All Pi 5 timings marked *(est.)*.** The only sourced CPU figure is YuNet on a Pi 4B at 6.2 ms for 160x120. The
  LaMa "~1 s on CPU" figure comes from an unattributed code comment.
- The CodeFormer and InsightFace weights licences (recalled as NC/research-only, not re-read).
- Whether OpenCV 5.x's `cv2.xphoto.LearningBasedWB` model data has any extra licence terms.
- The exact behaviour of pHash thresholds on real rescans of the same print. Build a small labelled set from real
  scans and tune.
- MobileSAM ONNX (Acly) export details and its real speed on arm64.
- That `cv2.FaceDetectorYN`, `cv2.xphoto.*WB` and `cv2.inpaint` behave as in 4.x on **OpenCV 5.1** (the current
  wheel). Pinning `opencv-*-headless<5` is a safe fallback.
- YuNet's real false-positive rate on rotated faces, which the orientation vote depends on.
- pyvips memory behaviour for random-access crops of strip TIFFs.
- Places2 dataset terms.
- The patent status of specific fade-restoration methods. The cited patents look expired by age, but this was not
  legally checked.
