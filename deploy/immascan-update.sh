#!/usr/bin/env bash
# Updates an ImmaScan install: pulls the image, takes the compose file that ships inside it,
# validates it with the local override, swaps it in and restarts the stack.
# Usage: immascan-update.sh [--no-start]    (run from systemd or by hand; output goes to the journal)
# Env:   IMMASCAN_DIR=/data/immascan  install dir with .env, compose.override.yaml and data/
#        IMMASCAN_SKIP_PULL=1         test hook only (local dry runs): use the local image as is, never pull
# Any failure exits non-zero before compose.yaml is touched.
set -euo pipefail

image=ghcr.io/birkanozer/immascan
no_start=0
case "${1:-}" in
  "") ;;
  --no-start) no_start=1 ;;
  *) echo "usage: ${0##*/} [--no-start]" >&2; exit 2 ;;
esac

cd "${IMMASCAN_DIR:-/data/immascan}"

tag=
if [ -f .env ]; then
  tag=$(sed -n 's/^IMMASCAN_TAG=//p' .env | tail -n1)
  tag=${tag//[\"\']/}
fi
image=$image:${tag:-latest}

cid=
cleanup() {
  rm -f compose.yaml.new
  if [ -n "$cid" ]; then docker rm -fv "$cid" >/dev/null; fi
}
trap cleanup EXIT

if [ "${IMMASCAN_SKIP_PULL:-}" = 1 ]; then
  echo "skipping pull (test hook)"
elif [ -f compose.yaml ]; then
  docker compose pull
else
  docker pull "$image"  # first install: no compose file yet
fi

# create from the id, so the file comes from exactly the image that was just pulled
id=$(docker image inspect --format '{{.Id}}' "$image")
cid=$(docker create "$id")
docker cp "$cid:/app/deploy/compose.yaml" compose.yaml.new

files=(-f compose.yaml.new)
if [ -f compose.override.yaml ]; then files+=(-f compose.override.yaml); fi
docker compose "${files[@]}" config -q

if [ -f compose.yaml ] && cmp -s compose.yaml compose.yaml.new; then
  echo "compose.yaml is current"
else
  if [ -f compose.yaml ]; then cp compose.yaml compose.yaml.prev; fi
  mv compose.yaml.new compose.yaml
  echo "compose.yaml updated from $image ($id)"
fi

# a stack stopped on purpose stays stopped (a crash-looping one counts as up, so a fixed release reaches it); only its files and images are updated
if [ "$no_start" = 1 ]; then
  echo "--no-start: not starting"
elif [ -z "$(docker compose ps --status running --status restarting -q)" ]; then
  echo "no ImmaScan container is running: not starting"
else
  mkdir -p export  # the compose file mounts it; created here it belongs to you, not to root
  docker compose up -d
fi
