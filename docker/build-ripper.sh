#!/bin/sh
# Builds the static immascan-ripper for $1 (amd64 | arm64) in the pinned rust image, on any build
# machine without emulation. Both Dockerfiles that ship the binary use it. Output in /out.
set -eu
case "$1" in
  amd64) cpu=x86_64 cc=x86_64-linux-gnu-gcc pkgs="gcc-x86-64-linux-gnu libc6-dev-amd64-cross" ;;
  arm64) cpu=aarch64 cc=aarch64-linux-gnu-gcc pkgs="gcc-aarch64-linux-gnu libc6-dev-arm64-cross" ;;
  *) echo "unknown architecture: $1" >&2; exit 2 ;;
esac
# the machine's own compiler comes with its own headers
if [ "$(dpkg --print-architecture)" = "$1" ]; then pkgs="gcc libc6-dev"; fi
apt-get update
# shellcheck disable=SC2086
apt-get install -y --no-install-recommends $pkgs musl
target=$cpu-unknown-linux-musl
rustup target add "$target"
export "CC_${cpu}_unknown_linux_musl=$cc"
export "CARGO_TARGET_$(echo "$cpu" | tr '[:lower:]' '[:upper:]')_UNKNOWN_LINUX_MUSL_LINKER=$cc"
cargo build --release --locked -p immascan-ripper --target "$target"
mkdir -p /out
cp "$CARGO_TARGET_DIR/$target/release/immascan-ripper" /out/

# The licences of what is linked in ask for their text to travel with the binary: the crates here, musl (Debian's package
# has the notice), and Rust's own library with its dependencies in the file that Rust makes for this.
licences=/out/THIRD-PARTY-LICENSES.txt
cargo tree --locked -p immascan-ripper -e normal --target "$target" --prefix none --no-dedupe -f '{p}' > /tmp/tree
sed -n 's/^\([^ ]*\) v\([^ ]*\)$/\1-\2/p' /tmp/tree | sort -u > /tmp/crates
section() { # name, texts
  [ -n "$2" ] || { echo "no licence text for $1" >&2; exit 1; }
  printf '\n===== %s =====\n%s\n' "$1" "$2"
}
section musl "$(cat /usr/share/doc/musl/copyright)" > $licences
grep -q ring- /tmp/crates # the list is not empty
while read -r crate; do
  section "$crate" "$(find "$CARGO_HOME"/registry/src/*/"$crate" -type f ! -name '*.rs' \
    \( -iname '*licen[cs]e*' -o -iname 'copy*' -o -iname 'notice*' \) -exec cat {} +)"
done < /tmp/crates >> $licences
cp "$(rustc --print sysroot)/share/doc/rust/COPYRIGHT-library.html" /out/RUST-LIBRARY-LICENSES.html
