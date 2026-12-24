#!/bin/sh
# Builds immascan-ripper for $1 in the pinned rust image, on any build machine without emulation: `amd64` | `arm64`, the
# static Linux program (both Dockerfiles that ship it use this), or `windows`. Output in /out.
# shortcut: `windows` on amd64 build machines only, add llvm-mingw's arm64 checksum when someone builds it on one.
set -eu
case "$1" in
  amd64) target=x86_64-unknown-linux-musl cc=x86_64-linux-gnu-gcc pkgs="gcc-x86-64-linux-gnu libc6-dev-amd64-cross musl" ;;
  arm64) target=aarch64-unknown-linux-musl cc=aarch64-linux-gnu-gcc pkgs="gcc-aarch64-linux-gnu libc6-dev-arm64-cross musl" ;;
  windows) target=x86_64-pc-windows-gnullvm cc=x86_64-w64-mingw32-clang pkgs="ca-certificates curl xz-utils" ;;
  *) echo "unknown system: $1" >&2; exit 2 ;;
esac
# the machine's own compiler comes with its own headers
if [ "$(dpkg --print-architecture)" = "$1" ]; then pkgs="gcc libc6-dev musl"; fi
apt-get update
# shellcheck disable=SC2086
apt-get install -y --no-install-recommends $pkgs
env=$(echo "$target" | tr a-z- A-Z_)
if [ "$1" = windows ]; then
  # LLVM's mingw-w64, the same as in scripts/cargo.sh: Debian's links libgcc, which is GPL
  mingw=/opt/mingw
  curl -sSfL --retry 3 -o /tmp/mingw.txz \
    https://github.com/mstorsjo/llvm-mingw/releases/download/20261215/llvm-mingw-20261215-ucrt-ubuntu-22.04-x86_64.tar.xz
  echo "7f4e94c4c3a22644d55d161c15c3c0cb4aae2373a83af87e460bb8c0af7058be  /tmp/mingw.txz" | sha256sum -c -
  mkdir $mingw
  tar -xJf /tmp/mingw.txz -C $mingw --strip-components=1
  export PATH="$PATH:$mingw/bin" "CARGO_TARGET_${env}_RUSTFLAGS=-C target-feature=+crt-static"
fi
rustup target add "$target"
export "CC_$(echo "$target" | tr - _)=$cc" "CARGO_TARGET_${env}_LINKER=$cc"
# builds of other checkouts share the cache in /target, and cargo goes by the time of a file: old code could count as fresh
find apps/ripper -name '*.rs' -exec touch {} +
cargo build --release --locked -p immascan-ripper --target "$target"
mkdir -p /out
if [ "$1" = windows ]; then
  exe=$CARGO_TARGET_DIR/$target/release/immascan-ripper.exe
  # only what every Windows 10 has: a compiler's or library's own DLL would be missing there
  windows='api-ms-win-.*|(advapi32|bcrypt|bcryptprimitives|comctl32|gdi32|kernel32|ntdll|ole32|shell32|user32|ws2_32)\.dll'
  dlls=$(llvm-readobj --coff-imports "$exe" | sed -n 's/^ *Name: \(.*\.dll\)$/\1/Ip')
  [ -n "$dlls" ] || { echo "no list of DLLs" >&2; exit 1; }
  ! echo "$dlls" | grep -Eivx "$windows" >&2 || { echo "these DLLs are not on the list of Windows' own" >&2; exit 1; }
  cp "$exe" /out/
else
  cp "$CARGO_TARGET_DIR/$target/release/immascan-ripper" /out/
fi

# The licences of what is linked in ask for their text to travel with the binary: the crates here, the C library (musl:
# Debian's package has the notice; Windows: mingw-w64's runtime and LLVM's libunwind), and Rust's own
# library with its dependencies in the file that Rust makes for this.
licences=/out/THIRD-PARTY-LICENSES.txt
cargo tree --locked -p immascan-ripper -e normal --target "$target" --prefix none --no-dedupe -f '{p}' > /tmp/tree
sed -n 's/^\([^ ]*\) v\([^ ]*\)$/\1-\2/p' /tmp/tree | sort -u > /tmp/crates
section() { # name, texts
  [ -n "$2" ] || { echo "no licence text for $1" >&2; exit 1; }
  printf '\n===== %s =====\n%s\n' "$1" "$2"
}
if [ "$1" = windows ]; then
  section mingw-w64 "$(cat $mingw/x86_64-w64-mingw32/share/mingw32/COPYING.MinGW-w64-runtime.txt)" > $licences
  section "LLVM libunwind" "$(cat $mingw/LICENSE.TXT)" >> $licences
else
  section musl "$(cat /usr/share/doc/musl/copyright)" > $licences
fi
grep -q ring- /tmp/crates # the list is not empty
while read -r crate; do
  section "$crate" "$(find "$CARGO_HOME"/registry/src/*/"$crate" -type f ! -name '*.rs' \
    \( -iname '*licen[cs]e*' -o -iname 'copy*' -o -iname 'notice*' \) -exec cat {} +)"
done < /tmp/crates >> $licences
cp "$(rustc --print sysroot)/share/doc/rust/COPYRIGHT-library.html" /out/RUST-LIBRARY-LICENSES.html
