# Run the published image

`ghcr.io/birkanozer/immascan` (amd64 and arm64). The compose file is not copied by hand: every image carries the one that matches it, and `immascan-update.sh` takes it from the image, so image and compose file never drift apart. Your own settings live in `compose.override.yaml` and `.env`, which are never touched.

Tags: `latest` (the release last promoted to `main`), `dev` (newest release build), `X.Y` (newest patch of a minor), `vX.Y.Z` (exact). Set `IMMASCAN_TAG` in `.env` to follow another one.

## Install

Needs Docker with Compose. The updater is also the installer (releases from the first one that ships this folder). From a clone of the repo:

```sh
sudo mkdir -p /data/immascan && sudo chown "$USER" /data/immascan   # any dir works: set IMMASCAN_DIR for it
cd /data/immascan && mkdir data export     # data: database and photos; export: where Folder targets write
cp /path/to/immascan/deploy/immascan-update.sh .
cat > compose.override.yaml <<'YAML'
services:
  immascan:
    user: "1000:1000"   # your uid:gid, so ./data and ./export need no chown (the image runs as 10001 by default)
YAML
echo IMMASCAN_TAG=latest > .env
./immascan-update.sh        # pulls the image and writes compose.yaml
```

On a first install nothing is running, so the updater only writes `compose.yaml`. Start once yourself:

```sh
docker compose up -d        # http://localhost:8470 : set the password right away
```

## Updates

`immascan-update.sh [--no-start]` does: `docker compose pull`, copy `/app/deploy/compose.yaml` out of the image it just pulled, check it with `docker compose config` together with your override, keep the old one as `compose.yaml.prev`, move the new one into place, `docker compose up -d`. If any step fails it exits non-zero and the current `compose.yaml` stays. If no ImmaScan container is running (you stopped it on purpose), files and images are still updated but nothing is started; a crash-looping container counts as running. Old images are not pruned: run `docker image prune -f` now and then. The updater script itself is a copy and is not updated with the image: copy it again from the repo when you upgrade. Rolling back: `mv compose.yaml.prev compose.yaml`, set `IMMASCAN_TAG` to the old version, `docker compose up -d`.

Daily, as a systemd **user** timer (assumes `/data/immascan`; otherwise edit `ExecStart` and add `Environment=IMMASCAN_DIR=...`):

```sh
mkdir -p ~/.config/systemd/user && cp /path/to/immascan/deploy/systemd/immascan-update.* ~/.config/systemd/user/
loginctl enable-linger "$USER"      # runs without a login session
systemctl --user daemon-reload && systemctl --user enable --now immascan-update.timer
journalctl --user -u immascan-update    # what it did
```

Stop or disable: `docker compose stop` (the updater then updates but does not start), `systemctl --user disable --now immascan-update.timer`.

## Override examples (`compose.override.yaml`)

`!reset` and `!override` need Docker Compose 2.24 or newer.

```yaml
services:
  immascan:
    user: "1000:1000"
    environment:
      IMMASCAN_LOG_LEVEL: debug
      IMMASCAN_TRUSTED_PROXIES: "172.18.0.1"   # reverse proxy IPs whose X-Forwarded-Proto is trusted  # leak-scan: allow
    mem_limit: 1g                              # Raspberry Pi
    # network_mode: host                       # host network, for mDNS scanner discovery once it ships (Linux), together with:
    # ports: !reset []

  model-insightface:                           # optional model runner, non-commercial weights downloaded by you
    image: ghcr.io/birkanozer/immascan-model:${IMMASCAN_TAG:-latest}
    restart: unless-stopped
    # Setting IMMASCAN_ACCEPT_LICENCE to "true" means you accept InsightFace's non-commercial
    # licence (shown in Settings > Models); only then does the runner download the weights.
    environment: {IMMASCAN_MODEL: insightface-buffalo_l, IMMASCAN_ACCEPT_LICENCE: ""}
    volumes: ["./models/insightface:/models"]
    user: "1000:1000"
    read_only: true
    tmpfs: ["/tmp"]
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
```

Then in Settings > Models add the runner at `http://model-insightface:8471` (the compose service name resolves on the compose network; a runner elsewhere on your LAN is `http://HOST-IP:8471`).

## Epson Scan 2 (scanners only Epson's driver supports)

Some Epson scanners, for example the EcoTank L3350 over USB, work only with Epson's own driver. ImmaScan cannot ship it; you add the official files in Settings > Scanner drivers (Linux amd64: the `.deb` bundle, which also has the Wi-Fi plugin; arm64: the source tarball, USB only). Only files on the checksum allowlist are accepted. Then run `docker compose up -d`: the one-shot `drivers` service (image `immascan-drivers`, no network, no Epson files inside) unpacks the packages, or builds the driver from source on arm64 (once per version, tens of minutes on a Pi), into the `drivers` volume, which the app reads (read-only) at `/drivers`; the uploads stay in `./data/drivers/files/`, the only folder the `drivers` service sees (read-only). The non-free Wi-Fi plugin is installed only after you accept Epson's licence on that page. A failed preparation does not stop the app; the page shows the end of its log and a "Retry preparation" button (a failure is not retried on its own; a new image version or changed files also prepare again). The `drivers` service needs no `user:`: it runs as 10001, owns the volume, and the app only reads it. It starts once the app is healthy, so a new driver shows up in the running app without a restart. The `drivers` volume holds Epson's files: do not copy or share it.

For USB, pass the bus through in `compose.override.yaml` (Linux only; Docker Desktop has no USB passthrough):

```yaml
services:
  immascan:
    devices: ["/dev/bus/usb:/dev/bus/usb"]   # never `privileged`
    group_add: ["7"]                          # gid of the group that owns /dev/bus/usb/*/* (lp here)
```

Over Wi-Fi, add the scanner's IP address on the same page.

To change the port, set `ports: !override ["9000:8470"]` (and keep the container side 8470).

## Worker container (optional)

By default one container does everything. With the `worker` profile, a second container from the same image (`python -m immascan_api.worker`, no ports) runs the heavy jobs, so a job that runs out of memory or crashes there never takes the web UI down. Worth it on a Raspberry Pi with 4 GB or more, or when you tag many faces. Add two lines to `.env` and run `docker compose up -d`:

```sh
COMPOSE_PROFILES=worker
IMMASCAN_DISPATCH=worker      # the app then runs only scans and leaves every other job to the worker
```

Where jobs run with the worker on: scans (`scan`) in the app container, which has the scanner (USB, `drivers` volume); everything else in the worker: import, split and crop, photo processing and dust, face detection and re-embedding, export, cleanup, place packs and map regions. The app keeps the queue (the jobs table in SQLite), the daily cleanup and the web UI. Both containers share `./data` and `./export`.

- Same user: if you set `user:` for `immascan` in `compose.override.yaml`, set the same for `worker`, or it cannot open the database.
- One host, local disk: SQLite in WAL mode is safe for two processes on one machine's local disk, not on a network filesystem (NFS, SMB). Docker Desktop's file sharing on macOS and Windows has not been tested with two containers.
- One worker: run a single `worker` container (`IMMASCAN_WORKERS` sets how many jobs it runs at once, default 1).
- Health: the worker touches `data/worker.heartbeat` every 10 s; its healthcheck and the app read it. When it is older than a minute and jobs other than scans are waiting, the header says "worker not running" and Settings > Platform support shows it. Each side also bumps a beat counter in the database: a job held by a container that stopped beating for a minute goes back to the queue (and a restarted container takes back its own jobs at once); a job whose process was killed (out of memory) fails as `worker_crashed` and can be retried from the Jobs screen.
- Updates: once the app has migrated the database to a newer version, an older worker finishes its running jobs and exits; `docker compose up -d` with the new image (what the updater runs) starts the matching one. Keep `stop_grace_period` under a minute.
- Memory on a Pi, starting points only (not set by default, not measured on a Pi yet): `mem_limit: 1g` on `immascan`, `mem_limit: 2g` on `worker`.

```yaml
services:
  immascan:
    user: "1000:1000"
    mem_limit: 1g
  worker:
    user: "1000:1000"
    mem_limit: 2g
```

To go back to one container: `docker compose rm -sf worker`, remove the two `.env` lines, `docker compose up -d`.

