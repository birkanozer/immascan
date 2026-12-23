#!/usr/bin/env bash
# On a Mac: packs core/examples/mac_probe.rs as an app without a paid signature. `probe.sh FOLDER` makes
# FOLDER/immascan-drive-check.zip; the page for its user is probe.md.
set -euo pipefail
cd "$(dirname "$0")/../../.."
out="$1"
app="$out/ImmaScan Drive Check.app"
rm -rf "$app"
mkdir -p "$app/Contents/MacOS"
export MACOSX_DEPLOYMENT_TARGET=11.0
halves=()
for target in aarch64-apple-darwin x86_64-apple-darwin; do
  cargo build --locked --release --target "$target" -p ripper-core --example mac_probe
  halves+=("target/$target/release/examples/mac_probe")
done
lipo -create -output "$app/Contents/MacOS/mac_probe" "${halves[@]}"
cp apps/ripper/mactest/Info.plist "$app/Contents/Info.plist"
plutil -lint "$app/Contents/Info.plist"
codesign --force --sign - "$app"
codesign --verify --strict --verbose=2 "$app"
lipo "$app/Contents/MacOS/mac_probe" -verify_arch arm64 x86_64
ditto -ck --keepParent "$app" "$out/immascan-drive-check.zip"
