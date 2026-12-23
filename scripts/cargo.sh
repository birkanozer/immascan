#!/usr/bin/env bash
# cargo without Rust on the host: runs `cargo <args>` in a pinned rust container as the calling user.
# Registry and target directory are cached on the host; the container also has the static (musl) target,
# the Windows target with LLVM's mingw-w64 (the same as in docker/build-ripper.sh), the Apple target for `clippy` only
# (nothing links without Apple's SDK, which may not be used here)
# and the tools the tests make disc images with (genisoimage, xorriso, mkudffs).
#   scripts/cargo.sh test -p ripper-core recover
#   scripts/cargo.sh build --release --target x86_64-unknown-linux-musl   (static binary)
#   scripts/cargo.sh build --release --target x86_64-pc-windows-gnullvm      (Windows program)
# CARGO_TARGET_DIR (inside the repo or ~/.cache/immascan) gives a run its own target directory, so
# that parallel runs do not wait for each other; the default is target/.
# shortcut: amd64 hosts only (the downloads), add the arm64 checksums when someone develops on one.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
cache="$HOME/.cache/immascan"
target="${CARGO_TARGET_DIR:-$repo/target}"
mkdir -p "$cache/cargo" "$target"

dockerfile='FROM rust:1.100.1-slim-trixie@sha256:bdf548b9314415469f081d13981d641e7720fb716ca288af2006993cdf8fd819
ADD --checksum=sha256:f035cdae94653ba549241b4ef9e442b35649e9f7f5c1ee462381571763a9ff8c \
    https://github.com/EmbarkStudios/cargo-deny/releases/download/0.22.3/cargo-deny-0.22.3-x86_64-unknown-linux-musl.tar.gz /tmp/deny.tgz
RUN tar -xzf /tmp/deny.tgz -C /usr/local/bin --strip-components=1 --wildcards "*/cargo-deny" && rm /tmp/deny.tgz \
 && rustup component add clippy rustfmt \
 && rustup target add x86_64-unknown-linux-musl aarch64-unknown-linux-musl x86_64-pc-windows-gnullvm aarch64-apple-darwin \
 && apt-get update && apt-get install -y --no-install-recommends musl-tools genisoimage xorriso udftools xz-utils \
 && rm -rf /var/lib/apt/lists/*
ADD --checksum=sha256:7f4e94c4c3a22644d55d161c15c3c0cb4aae2373a83af87e460bb8c0af7058be \
    https://github.com/mstorsjo/llvm-mingw/releases/download/20261215/llvm-mingw-20261215-ucrt-ubuntu-22.04-x86_64.tar.xz /tmp/mingw.txz
RUN mkdir /opt/mingw && tar -xJf /tmp/mingw.txz -C /opt/mingw --strip-components=1 --exclude "*/aarch64-w64-*" --exclude "*/armv7-w64-*" --exclude "*/i686-w64-*" \
 && rm /tmp/mingw.txz
ENV PATH=$PATH:/opt/mingw/bin CC_x86_64_pc_windows_gnullvm=x86_64-w64-mingw32-clang \
    CARGO_TARGET_X86_64_PC_WINDOWS_GNULLVM_LINKER=x86_64-w64-mingw32-clang \
    CARGO_TARGET_X86_64_PC_WINDOWS_GNULLVM_RUSTFLAGS="-C target-feature=+crt-static"'
image="immascan-cargo:$(sha256sum <<<"$dockerfile" | cut -c1-12)"
docker image inspect "$image" >/dev/null 2>&1 || docker build -t "$image" - <<<"$dockerfile" >&2

exec docker run --rm --init -u "$(id -u):$(id -g)" \
    -v "$repo:$repo" -v "$cache:$cache" -w "$PWD" \
    -e HOME=/tmp -e CARGO_HOME="$cache/cargo" -e CARGO_TARGET_DIR="$target" -e RUST_BACKTRACE -e CARGO_TERM_COLOR \
    "$image" cargo "$@"
