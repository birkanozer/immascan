#!/usr/bin/env bash
# Dev helper: fetch the weights that are not in the repo into ~/.cache/immascan/models, where the
# API finds them when IMMASCAN_WEIGHTS_DIR is unset: SFace face embedder (Apache-2.0, OpenCV Zoo),
# MI-GAN inpainting (MIT), DINOv2 ViT-S/14 with registers for near-duplicates (Apache-2.0,
# onnx-community 8-bit export), PP-OCRv3 English text detection and recognition for printed
# border dates (Apache-2.0, RapidOCR's ONNX export) and our orientation classifiers (release
# assets of this repo; v2 is a head on the DINOv2 file). The image build fetches the same files with the same checksums.
# Tests that need them skip, saying so, when they are absent.
set -euo pipefail
dest="$HOME/.cache/immascan/models"
mkdir -p "$dest"

fetch() {  # name url sha256 [optional]
    if [ -f "$dest/$1" ] && echo "$3  $dest/$1" | sha256sum -c --status; then
        echo "ok      $1"
        return
    fi
    if ! curl -fsSL -o "$dest/$1.part" "$2"; then
        rm -f "$dest/$1.part"
        [ "${4:-}" = optional ] && echo "skipped $1 (not published yet)" && return
        return 1
    fi
    echo "$3  $dest/$1.part" | sha256sum -c -
    mv "$dest/$1.part" "$dest/$1"
}

fetch face_recognition_sface_2021dec.onnx \
    https://github.com/opencv/opencv_zoo/raw/26cc381e/models/face_recognition_sface/face_recognition_sface_2021dec.onnx \
    0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79
fetch migan_pipeline_v2.onnx \
    https://huggingface.co/andraniksargsyan/migan/resolve/406830d0fa60666da0071c342ad2fbc8f30c5c64/migan_pipeline_v2.onnx \
    6f1f3530a1a2324b19752018ce756088b07973cda8d7d890034ace5c8a48c40b
fetch dinov2_with_registers_small_quantized.onnx \
    https://huggingface.co/onnx-community/dinov2-with-registers-small/resolve/ec7abea1a8757ec4f9f7b26399d31234ffaa6e6a/onnx/model_quantized.onnx \
    d7d5064eb17fd64cc6d1823198939180dd0ee7d274f78a12b9d6463037afacf9
rapidocr=https://huggingface.co/SWHL/RapidOCR/resolve/1cfba2e90fc938db55889873735088de210cc173
fetch en_PP-OCRv3_det_infer.onnx "$rapidocr/PP-OCRv4/en_PP-OCRv3_det_infer.onnx" \
    f139598bc2af4e4b6fe98dec11574e30edfdd91fc94ac1425c18ace3bd5a866b
fetch en_PP-OCRv3_rec_infer.onnx "$rapidocr/PP-OCRv3/en_PP-OCRv3_rec_infer.onnx" \
    ef7abd8bd3629ae57ea2c28b425c1bd258a871b93fd2fe7c433946ade9b5d9ea
fetch orientation-v1.onnx \
    https://github.com/birkanozer/immascan/releases/download/orientation-v1/orientation-v1.onnx \
    89991849c486286ae058c116bd169419bbca7acca78d997e7f71d1ba2bffc5af optional
fetch orientation-v2.npz \
    https://github.com/birkanozer/immascan/releases/download/orientation-v2/orientation-v2.npz \
    175ecb6c792cec63cac45b767a8420619916bed477730d66fdb5b1137880f788 optional
