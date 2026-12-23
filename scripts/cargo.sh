#!/usr/bin/env bash
# cargo without Rust on the host: runs `cargo <args>` in a pinned rust container as the calling user.
# Registry and target directory are cached on the host; the container also has the static (musl) target
# and the tools the tests make disc images with (genisoimage, xorriso, mkudffs).
#   scripts/cargo.sh test -p ripper-core recover
#   scripts/cargo.sh build --release --target x86_64-unknown-linux-musl   (static binary)
# CARGO_TARGET_DIR (inside the repo or ~/.cache/immascan) gives a run its own target directory, so
# that parallel runs do not wait for each other; the default is target/.
# shortcut: amd64 hosts only (the cargo-deny download), add the arm64 checksum when someone develops on one.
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
 && rustup target add x86_64-unknown-linux-musl aarch64-unknown-linux-musl \
 && apt-get update && apt-get install -y --no-install-recommends musl-tools genisoimage xorriso udftools \
 && rm -rf /var/lib/apt/lists/*'
image="immascan-cargo:$(sha256sum <<<"$dockerfile" | cut -c1-12)"
docker image inspect "$image" >/dev/null 2>&1 || docker build -t "$image" - <<<"$dockerfile" >&2

exec docker run --rm --init -u "$(id -u):$(id -g)" \
    -v "$repo:$repo" -v "$cache:$cache" -w "$PWD" \
    -e HOME=/tmp -e CARGO_HOME="$cache/cargo" -e CARGO_TARGET_DIR="$target" -e RUST_BACKTRACE -e CARGO_TERM_COLOR \
    "$image" cargo "$@"
