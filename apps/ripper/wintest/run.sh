#!/usr/bin/env bash
# The Windows program under Wine: the unit tests of all crates, the command line, the window (ui.sh), the installer (setup.sh), and in QEMU a read of
# vmtest's damaged CD (vm.sh). Prints WINTEST PASS. Outside the gate; needs Docker, and /dev/kvm to be quick.
# Wine hands the commands for a drive on to Linux: this shows our structures and window, not what Windows allows or answers
# (drive.ps1 on a real one).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
target=x86_64-pc-windows-gnullvm
built="${CARGO_TARGET_DIR:-$repo/target}/$target/release"
work=$(mktemp -d "${TMPDIR:-/tmp}/immascan-wintest-XXXXXX")
trap 'rm -rf "$work"' EXIT
mkdir "$work/bin" "$work/ui"

"$repo/scripts/cargo.sh" test --no-run --target $target --workspace --lib --bins --message-format=json |
    grep -o '"executable":"[^"]*"' | cut -d'"' -f4 | xargs -I{} cp {} "$work/bin/"
"$repo/scripts/cargo.sh" build --release --target $target -p immascan-ripper
"$repo/scripts/cargo.sh" build --release --target $target -p ripper-core --example read_disc
cp "$built/immascan-ripper.exe" "$built/examples/read_disc.exe" "$work/"
docker build -q -t immascan-wintest "$here" >/dev/null

wine=(docker run --rm --init -u "$(id -u):$(id -g)" --network none -v "$here:/bench:ro" -v "$work:/work" immascan-wintest)
"${wine[@]}" bash -c 'bash /bench/tests.sh /work/bin/*.exe'
"${wine[@]}" bash /bench/ui.sh /work/immascan-ripper.exe /work/ui
docker buildx build -q -f "$repo/docker/Dockerfile.ripper" --target setup -o "$work/setup" "$repo"
"${wine[@]}" bash -c 'bash /bench/setup.sh /work/setup/*.exe'
"$here/vm.sh" "$work"
echo "WINTEST PASS"
