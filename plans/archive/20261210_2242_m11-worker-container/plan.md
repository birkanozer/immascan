# m11-worker-container — plan

Goal: heavy jobs (split, render, faces, export, map downloads) can run in a separate container, so the
API stays responsive and a worker crash or out-of-memory kill never takes the web UI down. Optional:
the single-container install keeps working unchanged and stays the default.

## Design (rulings)
- Same image, second command: `immascan worker` (or `python -m immascan_api.worker`). No new image.
- Opt-in: compose profile `worker` in `deploy/compose.yaml` and `compose.dev.yaml`; README/platform page
  explain when to use it (Pi with 4 GB+, heavy face work). Default install unchanged.
- The API keeps the queue (jobs table in SQLite). Env `IMMASCAN_DISPATCH=api|worker|both`
  (default `api`, = today's behaviour). With the worker profile the API runs with `worker` off
  (`IMMASCAN_DISPATCH=none` on the API service) and the worker container runs the dispatcher.
- Shared state: the same `/data` volume (SQLite WAL on one host's local disk is safe across two
  processes; network filesystems are not, documented).
- Claiming must be safe with two dispatchers: atomic claim (UPDATE … WHERE status='queued' with a
  RETURNING / rowcount check) plus a lease/heartbeat column so a job held by a dead worker is
  re-queued after the lease expires (replaces "re-queue running jobs at API start", which would
  steal jobs from a live worker). Migration 0005 if columns are needed.
- Worker health: heartbeat row/file; the API exposes worker status so the header job indicator and
  the platform page can say "worker not running" when jobs sit queued and no heartbeat is fresh.
- Hardened like the API container (read-only root fs, no-new-privileges, cap_drop ALL, non-root);
  no ports. Driver volume / USB only where the scan jobs run: scanning stays in the API container
  (it needs the device), so scan jobs are pinned to the API dispatcher; document which job kinds
  run where.
- Memory notes for Pi: per-container `mem_limit` suggestions in docs, not enforced defaults.

## Tasks
- t01 dispatch modes, atomic claim + lease, re-queue by lease, job kinds pinned (scan stays in API).
- t02 worker entrypoint, compose profile (prod + dev), health/heartbeat surfaced in API + UI, docs
  (README, deploy/README, platform page EN/TR, CHANGELOG, DECISIONS), container smoke for both modes.

## Done when
- Gate green; a test runs two dispatchers on one DB and every job runs exactly once; a killed worker's
  job is re-queued after the lease; the compose `worker` profile starts and processes a job in the
  container smoke test on amd64 (arm64 build check).

## Deviations (implementation)
- `IMMASCAN_DISPATCH` takes `api` (default) or `worker` and is read by the API only. `api`: the API
  runs every kind (also safe with a worker container next to it, which is the plan's `both`).
  `worker`: the API runs only the pinned kinds (`scan`), which is what the plan's `none` has to
  mean once scans stay in the API. The worker process always takes every kind except the pinned
  ones. A compose profile cannot change another service's environment, so the worker profile is
  two lines in `.env`: `COMPOSE_PROFILES=worker` and `IMMASCAN_DISPATCH=worker`.
- No wall-clock lease (review r1: the Pi has no RTC and NTP steps the clock). Migration 0005 adds
  `jobs.owner` (`<role>:<claim id>`, one claim per run) and a `dispatchers` table (role, beat). Each
  dispatcher (`api`, `worker`; one per role) bumps its beat every 10 s tick. Another dispatcher
  re-queues a role's running jobs only after it has itself seen that beat unchanged for 60 s of
  its own `time.monotonic()`, and only kinds it runs itself, so scans go back only by the API.
  At start a dispatcher re-queues its own role's leftovers at once (as before m11; the API also
  takes rows claimed before owners existed).
- Destructive handlers (scan, scan_split, scan_crop, import) check `jobs.owns()` (a no-op UPDATE,
  so it holds the write lock) inside the transaction of their final commit; a run that lost its
  job raises `job_lost` and keeps nothing (a scan deletes its file; an import keeps the upload,
  which is the live run's input). Beats and results retry for up to 30 s on "database is
  locked"; `faces.embed_missing` commits per vector.
- The worker re-checks `at_head` every tick: once a newer API has migrated the DB it stops
  claiming, finishes its running jobs and exits 1. `stop_grace_period: 30s` on both services,
  under the 60 s window (the beat stops at SIGTERM while a job may run on until the kill).
- Worker heartbeat is a file (`/data/worker.heartbeat`, touched every tick before the DB work,
  so a slow DB does not make a live worker look down), read by the healthcheck and the API. The
  worker does not migrate; it waits for the API via `depends_on: service_healthy` and refuses to
  start on a DB that is not at head.
