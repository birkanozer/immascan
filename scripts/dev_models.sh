#!/usr/bin/env bash
# Dev helper: fetch the weights that are not in the repo into ~/.cache/immascan/models, where the
# API finds them when IMMASCAN_WEIGHTS_DIR is unset: SFace face embedder (Apache-2.0, OpenCV Zoo),
# MI-GAN inpainting (MIT) and our orientation classifier (release asset of this repo). The image
# build fetches the same files with the same checksums.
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
fetch orientation-v1.onnx \
    https://github.com/birkanozer/immascan/releases/download/orientation-v1/orientation-v1.onnx \
    89991849c486286ae058c116bd169419bbca7acca78d997e7f71d1ba2bffc5af optional
