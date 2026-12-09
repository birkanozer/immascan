# m08-publish — plan

Outcome: the repo is public, release images are on GHCR, and this machine runs the released
version from GHCR, updating itself daily, including its compose file.

Estimate: ~2 h (3 tasks). Actual: (filled at release).

## Decisions (user, 2026-12-10)
- Repo public; GitHub Actions on; GHCR packages public.
- Install on this machine at `/data/immascan`, port 8470; after installing, stop the services
  (the user starts them when wanted).
- Update once a day, not every 15 minutes. The user tries dev builds locally.
- The compose file must not go stale: it is updated together with the image.

## Rulings (main loop)
- **Channel:** the permanent install tracks `:latest` (= the release last promoted to `main`).
  Dev builds are tried locally. Changing it is one line (`IMMASCAN_TAG` in `.env`).
- **Compose comes from the image itself:** every core image carries its matching
  `deploy/compose.yaml` at `/app/deploy/compose.yaml`. The host updater pulls the image, copies
  that file out of it (`docker create` + `docker cp`, no socket inside the app), validates it
  with `docker compose config`, keeps the previous one as `compose.yaml.prev`, then runs
  `docker compose up -d`. Local settings live in `compose.override.yaml` and `.env`, which the
  updater never touches. The app container never controls Docker.
- **Updater:** `deploy/immascan-update.sh` + systemd **user** units (`immascan-update.service`
  + `.timer`, `OnCalendar=daily`, `Persistent=true`), with `loginctl enable-linger` so the timer
  runs without a login session. Before replacing the compose file, the updater checks it was
  extracted from the image it just pulled.
- **Data ownership:** the local `compose.override.yaml` sets `user: "1000:1000"` (the owner of
  `/data`) instead of chowning to 10001, so no sudo is needed.
- **Image tags** (GitHub Actions, on a `v*` tag push): `vX.Y.Z`, `X.Y`, `dev`; on a push to
  `main` the commit's release tag image is also tagged `latest`. Native runners:
  `ubuntu-24.04` (amd64) and `ubuntu-24.04-arm` (arm64), pushed by digest and merged into one
  manifest. Tests stay local (the gate); Actions only builds and publishes (ADR 0008).

## Tasks
- **t01 release workflow:** `.github/workflows/release.yml` (tag → build both images per arch
  natively → push by digest → merge manifest with tags; `main` push → retag `latest`;
  `workflow_dispatch` with a tag input to publish an existing tag), OCI labels
  (source, licence, version), GHCR names `ghcr.io/birkanozer/immascan` and
  `ghcr.io/birkanozer/immascan-model`; `docker-bake.hcl` keeps local use working.
- **t02 deploy kit:** `deploy/compose.yaml` (GHCR image, `${IMMASCAN_TAG:-latest}`, hardening
  from the repo compose, data `./data`), copied into the core image at
  `/app/deploy/compose.yaml`; `deploy/immascan-update.sh` (pull → extract → validate → swap →
  up -d; `--no-start` flag; logs to journal); `deploy/systemd/immascan-update.{service,timer}`;
  `deploy/README.md` (install, override examples, how to stop/disable). Root `compose.yaml`
  stays the build-it-yourself example. Test the script with shellcheck-clean bash and a dry run
  against a locally built image.
- **t03 publish + install (main loop):** make the repo public; release m08 into dev as v0.2.0
  (the tag push runs the workflow; v0.1.0 is not republished: its tree has neither the workflow
  nor the compose file inside the image); make the packages public, verify `docker pull` of both
  images for both arches;
  install at `/data/immascan` (compose from the image, override, `.env`), enable linger + timer,
  run once, check health, then stop the services and leave the timer enabled.

## Open item for the user
- The user chose to promote v0.1.0 to `main` (done), but v0.1.0 images cannot be used by the
  updater. The install is pinned to `IMMASCAN_TAG=v0.2.0` until the user promotes v0.2.0 to
  `main`; then `.env` switches to `latest`.
