#!/usr/bin/env bash
# Dev helper: copy exiftool (Perl, GPL/Artistic) out of the published image into
# ~/.cache/immascan/exiftool, where the API tests pick it up when no system exiftool exists.
set -euo pipefail
image="${1:-ghcr.io/birkanozer/immascan:latest}"
dest="$HOME/.cache/immascan/exiftool"
mkdir -p "$dest"
cid=$(docker create "$image")
trap 'docker rm "$cid" >/dev/null' EXIT
docker cp "$cid:/usr/bin/exiftool" "$dest/exiftool"
docker cp "$cid:/usr/share/perl5/Image" "$dest/"
docker cp "$cid:/usr/share/perl5/File" "$dest/" 2>/dev/null || true
PERL5LIB="$dest" "$dest/exiftool" -ver
