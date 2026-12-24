#!/usr/bin/env bash
# Dev helper: our own ffmpeg and ffprobe (LGPL, docker/build-ffmpeg.sh) for the video tests, which fail
# without them. Built from docker/Dockerfile (some minutes), or copied out of an image of ours that is
# at the same version:
#   scripts/dev_ffmpeg.sh [image]
# They go to ~/.cache/immascan/ffmpeg/<pin>: after a change of version or options the tests ask for them again.
set -euo pipefail
cd "$(dirname "$0")/.."
# the same in apps/api/tests/conftest.py
pin=$({ grep -hE '^(ENV FFMPEG_URL|ADD .*FFMPEG_URL)' docker/Dockerfile; cat docker/build-ffmpeg.sh; } | sha256sum | cut -c1-12)
dest="$HOME/.cache/immascan/ffmpeg/$pin"
image="${1:-}" from=/app/bin
if [ -z "$image" ]; then
  image=immascan-ffmpeg:$pin from=/out
  docker build -f docker/Dockerfile --target ffmpeg -t "$image" .
fi
cid=$(docker create "$image" true)
trap 'docker rm "$cid" >/dev/null; [ "$from" = /app/bin ] || docker rmi "$image" >/dev/null' EXIT
mkdir -p "$HOME/.cache/immascan"
part=$(mktemp -d "$HOME/.cache/immascan/ffmpeg-XXXXXX")
for f in ffmpeg ffprobe COPYING.LGPLv2.1 FFMPEG-SOURCE.txt; do docker cp -q "$cid:$from/$f" "$part/$f"; done
wanted=$(grep -oP '^ENV FFMPEG_URL=.*/ffmpeg-\K[0-9.]+(?=\.tar)' docker/Dockerfile)
got=$("$part/ffmpeg" -version | head -1)
case "$got" in "ffmpeg version $wanted "*) ;; *) echo "wanted ffmpeg $wanted, found: $got" >&2; rm -r "$part"; exit 1 ;; esac
mkdir -p "${dest%/*}" && rm -rf "$dest" && mv "$part" "$dest" && chmod 755 "$dest"
echo "$got in $dest"
