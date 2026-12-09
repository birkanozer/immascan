# 09 — Deployment

Container only. No Dokploy, no Traefik; LAN access via a published port (default `8470`).

## Images

- **`ghcr.io/<owner>/immascan:<version>`** (and `:latest`): multi-arch amd64/arm64.
  - Multi-stage build: Bun builds the static web export, then a Debian-slim Python
    runtime with libvips, sane-utils, sane-airscan, libimage-exiftool-perl and the
    built-in ONNX models.
  - Base images pinned by digest.
- **`ghcr.io/<owner>/immascan-model:<version>`**: model runner, multi-arch, no weights
  inside.
- **epsonscan2 variant:** never published. `docker/Dockerfile.epsonscan2` + README steps;
  the user downloads Epson's packages and runs `docker build`. amd64 only.

Publishing to GHCR happens when the repo goes public (decision deferred). Until then
images are built locally (`docker buildx bake`).

## Compose examples (`compose.yaml` in repo, documented in README)

- **Linux (mDNS discovery + optional USB):** `network_mode: host`, volume
  `/data/immascan:/data`, optional `devices: [/dev/bus/usb:/dev/bus/usb]`.
- **macOS / Windows Docker Desktop:** bridge network, `ports: ["8470:8470"]`, scanner
  added by URL in settings.
- **Optional model runner** (commented block):

```yaml
  model-insightface:
    image: ghcr.io/<owner>/immascan-model:<version>
    environment: { IMMASCAN_MODEL: insightface-buffalo_l, IMMASCAN_ACCEPT_LICENCE: "true" }
    volumes: [ "./models/insightface:/models" ]
```

## Hardening defaults in the example

Non-root uid, `read_only: true` + tmpfs `/tmp`, `cap_drop: [ALL]`,
`security_opt: [no-new-privileges:true]`, json-file log rotation, healthcheck on
`/api/health`, memory limit commented with Pi guidance.

## Config (env)

- `IMMASCAN_DATA=/data`, `IMMASCAN_PORT=8470`, `IMMASCAN_WORKERS=1`.
- `IMMASCAN_MAX_UPLOAD_MB=500`, `IMMASCAN_LOG_LEVEL=info`.
- `*_FILE` variants for any pre-provisioned secret.

## Reference install

The author's LAN host runs the Linux compose with host networking. Backups are not
needed by design (staging area), but `/data/faces` + `immascan.db` hold the people and
samples. README suggests copying them if you care about recognition history.
