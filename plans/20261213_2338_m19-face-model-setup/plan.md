# m19-face-model-setup — one-step InsightFace setup (v1.9.0)

Source of truth for scope: BACKLOG `m19-face-model-setup` (t01–t02).

## Today
- Model runner: `apps/model-runner` (`registry.py`: entries with pinned URL + sha256 + licence;
  weights downloaded into its /models volume only when `IMMASCAN_ACCEPT_LICENCE=true`),
  image `ghcr.io/birkanozer/immascan-model`, `docker/Dockerfile.model-runner`.
- In `deploy/compose.yaml` the `model-insightface` service is a commented example; the user must
  copy it from the README, set the env var, restart, then type `http://model-insightface:8471`
  in Settings › Models (`runners.py`, `models_api.py`, web `ModelsSettings`).

## Decisions (user, 2026-12-14)
- The runner service ships enabled in compose and runs by default: idle and light until weights
  are downloaded; one line (documented) turns it off.
- Licence acceptance moves to the UI: Settings › Models shows the InsightFace licence text and an
  "Accept and download" button; the app tells the runner to download (the app still never
  manages Docker). The env var stays as a pre-provisioning path.
- Default pack: buffalo_l on amd64, buffalo_s on arm64; changeable in Settings. Embeddings keep
  their `model_id` (hard rule): switching packs re-embeds named samples from their stored crops.
- Runner address filled in automatically (default `http://model-insightface:8471`, reachable
  check); status in the UI: not downloaded / downloading (progress) / ready / error;
  remove and re-download.

## Shape
- Runner API: `POST /accept` (records acceptance in its volume, starts the download), progress in
  `GET /health` or `GET /models`; registry gains buffalo_s (pinned URL + sha256 + size, same
  hosting as buffalo_l); per-arch default.
- App: auto-registers the default runner when it answers; Models page drives accept/download/
  status; LAN-only rule for runner URLs stays.
- Memory of the idle runner measured on amd64 and arm64 (state it in the README platform table).

## Done when
- Fresh dev compose: open Settings › Models → Accept and download → faces detected and named with
  no file edits. Tests for accept/download/progress/sha mismatch; README "Face recognition"
  rewritten; CHANGELOG; BACKLOG m19 removed.
