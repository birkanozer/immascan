#!/usr/bin/env bash
# Dev helper: fetch the SFace face embedder (Apache-2.0, OpenCV Zoo) into
# ~/.cache/immascan/models, where the API finds it when IMMASCAN_WEIGHTS_DIR is unset. The weights
# are not in the repo; the image build fetches the same file with the same checksum.
# Face tests skip, saying so, when it is absent.
set -euo pipefail
dest="$HOME/.cache/immascan/models"
name=face_recognition_sface_2021dec.onnx
url="https://github.com/opencv/opencv_zoo/raw/26cc381e/models/face_recognition_sface/$name"
sha=0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79
mkdir -p "$dest"
curl -fsSL -o "$dest/$name.part" "$url"
echo "$sha  $dest/$name.part" | sha256sum -c -
mv "$dest/$name.part" "$dest/$name"
