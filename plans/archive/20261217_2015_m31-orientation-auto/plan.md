# m31-orientation-auto — both orientation models in the image, a benchmark picks one

Branch `feature/m31-orientation-auto` from dev at v1.23.0. User request (2026-12-17): ship both
orientation models in the image, benchmark them on 10 open-licence photos at first setup, use v2 when it
averages under 1 s per photo, else v1; show the time and the choice in Settings; the user can change it.
Unattended: the agent makes the rulings below; the user reviews at milestone exit.

## Tasks

- [x] t01 Benchmark photos: 10 public-domain / CC0 old photographs from Wikimedia Commons, 640 px long
  side (what the classifier sees), upright in `immascan_api/orientation_bench/` with SOURCES.md.
- [x] t02 `orientation.py`: job `orientation_benchmark` (warm-up, then v1 and v2 on photo i turned i % 4
  quarter turns; mean ms and correct count each), stored as setting `orientation_benchmark`; choice
  setting `orientation_choice` (`auto`, `v1`, `v2`); `active(db)` resolves env > manual > benchmark > v1,
  and v2 only when its files are pinned. Queued at start once when v2 is ready and nothing is measured.
- [x] t03 API: `GET/PUT /api/settings/orientation`, `POST /api/settings/orientation/benchmark` (202 job).
- [x] t04 Split reads the active model from the DB once per cut (worker and API alike, no restart).
- [x] t05 Image: the Dockerfile requires both orientation files (sha256 pinned, build fails otherwise);
  `dev_models.sh` no longer treats them as optional.
- [x] t06 Web: Settings > General "Orientation model" block (choice select, numbers, Run benchmark again
  with job progress, v2 disabled with its reason, env override note); Help tooltip; EN/TR; Jobs kind.
- [x] t07 Tests: pytest (benchmark, pick rule incl. over 1 s, env override, missing v2, manual choice kept
  over a re-run, start-up queue); bun (block logic).
- [x] t08 Docs: README, CHANGELOG, DECISIONS, BACKLOG; gate, e2e.

## Rulings (agent, 2026-12-17)

1. The choice is `auto` (default: the benchmark's pick), `v1` or `v2`. A manual `v1`/`v2` sticks: a later
   benchmark updates the numbers and its pick, but the model stays the user's until they choose
   "Automatic" again. `IMMASCAN_ORIENTATION`, when set, wins over both (shown in Settings).
2. Pick rule: v2 when its files are present and pinned and its mean is under 1000 ms per photo, else v1.
   Correctness is shown, not used (the user's rule is time only; both models got 10/10 here).
3. Timing: one untimed warm-up call per model (session load and pin hashing happen once per worker
   process, so they are not a per-photo cost), then the classifier alone on each photo at 640 px, the
   way `imaging.orient` calls it (same threads: it runs as a job in the worker pool). Face voting is the
   same for both models and left out.
4. Start-up: queued once when v2 is ready and no result is stored (no job without v2: there is nothing
   to choose; checked again at the next start). Without a result the model is v1.
5. Photos already cut are not re-oriented when the model changes: orientation runs only on a new cut
   (a re-cut keeps its rotation, as before); the help says so.
6. The model is read from the DB once per split/crop job, so the API and the worker container follow a
   change at their next cut without a restart.

## Results

- This machine (x86, the start-up job in the e2e run, worker pool, 2 threads): v1 13.5 ms, v2 458.7 ms per photo,
  10/10 right each, pick v2, job 6.5 s. Direct call: v1 8.2 ms, v2 363 ms.
- Gate green (pytest 571 s); e2e 13 passed, 1 skipped (first run caught `.hint` lines in the new block, fixed).
