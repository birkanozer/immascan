# Test bench, ImmaScan full gate (branch dev, 8 cores)

Logs: /tmp/gate-bench-0826/

## Gate steps (gate-par.sh, wall 14m42s)
| step | seconds | exit |
|---|---|---|
| ruff check + format | 0 | 0 |
| mypy | 5 | 0 |
| pytest -q | 882 | 0 |
| web lint + typecheck + bun test | 23 | 0 |
| check_fixtures + leak_scan | 2 | 0 |

Sum of steps ~912s, wall 882s plus startup: pytest alone bounds the gate. No failures; the
test_leak_scan.py flake did not recur.

## pytest instrumented (separate run)
- 1003 passed, 4 skipped, 1540s (25m44s wall). Slower than the 882s in the gate run; the
  difference is unexplained (the 3s collect run overlapped, the box had other load: 12.9 GB used before).
- CPU 81% of one core (user 1142s + sys 117s over 1544s wall), max RSS 4.1 GB.
- free -m used: 12915 -> 14338 MB, buff/cache 7.7 -> 12.6 GB. /tmp/pytest-of-birkan: 0 after the run
  (tmp_path_retention_policy "failed" works).
- Collection: 2.8s (`--collect-only -q`); import cost is not an issue.
- Setup vs call: every listed entry is `call`; no setup/teardown above 0.5s.

## Top 10 slow tests (share of the 1540s run)
| s | % | test |
|---|---|---|
| 27.3 | 1.8 | test_restore::test_render_stores_the_vector_and_a_rescan_matches_both_ways |
| 26.4 | 1.7 | test_restore::test_duplicates_are_flagged |
| 22.6 | 1.5 | test_imports::test_platform_reports_this_install |
| 19.8 | 1.3 | test_restore::test_dust_flow |
| 18.0 | 1.2 | test_jobs::test_worker_process_runs_jobs_beats_and_stops_on_sigterm |
| 16.6 | 1.1 | test_restore::test_photos_without_a_vector_get_one_at_start |
| 14.8 | 1.0 | test_restore::test_toggling_a_step_back_is_instant |
| 14.7 | 1.0 | test_restore::test_recut_drops_render_and_dust |
| 13.7 | 0.9 | test_restore::test_colour_preview_matches_full_render_with_clahe |
| 13.7 | 0.9 | test_restore::test_a_render_of_a_photo_cleaned_up_meanwhile_leaves_nothing |

Top 10 = 188s (12%); the 25 listed all take 11 to 27s, 22 of them in test_restore.py
(~380s, 25%). The cost is spread over many 10s+ tests, not a handful.

## Diagnosis: no test parallelism (serial pytest, ~one core of 8)
Evidence: pytest is the only step that matters, CPU 81% of one core, long per-test call times
(image rendering), negligible collection and setup. Recommendation: add pytest-xdist
(not installed now) and run `-n 6 --dist loadfile` (test_tiles.py has a module-scoped fixture).
Expected pytest step ~4 to 6x faster if tests scale. Before keeping it: `-n0` vs `-n 6`, same
pass count (1003/4), no new flakes (skill section 4).

Checklist result:
- tmp_path only: apps/api/tests/conftest.py autouse fixture sets IMMASCAN_DATA and
  IMMASCAN_WEIGHTS_DIR under tmp_path/tmp_path_factory; SQLite per test, no shared DB. OK.
- ports: sftp_server, FTP (test_export), Nominatim (test_geo), tiles bind port 0. OK.
- module-level state: conftest mutates os.environ PATH/PERL5LIB at import (idempotent, same in every worker). OK.
- Not verified: scripts/tests/test_leak_scan.py runs git subprocesses (line 83); I did not confirm it is
  confined to tmp dirs, so it stays the first suspect for any xdist flake. Fixed paths grep
  (/tmp, /data) hit several test files (test_drivers_prepare, test_scanning, test_jobs, ...); not
  inspected, they may be string literals. Check before enabling.
- Memory: 4.1 GB RSS serial; 6 workers could need several GB more (31 GB box, fine).

## Skill problems
- gate-par.sh prints no total wall time and no live progress; with a 15 min gate the harness
  auto-backgrounds a foreground call after 180s, so it must be run with run_in_background.
- SKILL.md section 6 does not say to run gate-par.sh and the instrumented pytest one after the
  other (running both at once skews timings); this doubles pytest time (~40 min total here).
- The gate key in CLAUDE.md is `- gate:` (list item); the value must be parsed with sed.

## xdist trial (fix/batch-2)

Checklist items closed by reading the code: scripts/tests/test_leak_scan.py runs git only with
`-C <tmp_path/repo>` and GIT_CONFIG_GLOBAL/SYSTEM=/dev/null; the fixed-path hits are harmless
(test_jobs: engine guard refuses /var/tmp, nothing written; test_api: asserts the default data
string; test_drivers_prepare: asserts /tmp/postinst-ran does not exist; test_driver_allowlist_add:
read-only probe). No test writes outside tmp_path. pytest-xdist 3.9.0 added as a dev dependency.

Measured with a model-training job (4 threads) running on the box, so absolute times are about
2x the earlier serial run (882 s); compare the rows with each other only.

| Run | Wall | CPU% (time -v) | Max RSS (largest process) | Result |
|---|---|---|---|---|
| `-n0 -p no:cacheprovider` | 29:06 | 86% | 4.0 GB | 1003 passed, 4 skipped |
| `-n 6 --dist loadfile -p no:cacheprovider` | 17:39 | 172% | 2.5 GB | 1003 passed, 4 skipped |

- Same counts, no failures: safe. Speed-up only 1.65x: with loadfile the slowest module
  (test_restore.py, image rendering) runs on one worker and bounds the wall time; time -v CPU% and
  RSS cover only the processes it waited on, not the sum of the workers.
- Whole-box memory during the gate run (free, sampled every 5 s, all steps incl. other users):
  baseline 13.5 GB used, peak 20.8 GB, so about 7.3 GB for the gate with 6 workers. Below the 12 GB
  threshold, so -n 4 was not tried.
- Gate (CLAUDE.md `- gate:` now has `pytest -q -n 6 --dist loadfile`; addopts unchanged):
  ruff 1 s, mypy 69 s, pytest 1019 s, web 107 s, fixtures+leak scan 9 s, TOTAL 1019 s wall, all ok
  (previous serial gate 14m42s with an idle box).
- Next lever if wall time matters: split test_restore.py or use `--dist loadscope`/`load` after
  moving its module-scoped fixtures, so its tests spread over workers.

## Follow-up (m32 track C, 2026-12-18): `--dist load`

Tests grew to 1097 passed, 4 skipped. One full run each, `-n 6`, on a busy box (other agents ran
tests and builds; load average 7 to 16, so wall times are noisy):

| dist | wall | result |
|---|---|---|
| `loadfile` (previous gate) | 11m19s | 1097 passed, 4 skipped |
| `load` | 8m39s | 1097 passed, 4 skipped |

- Same counts, no failures. test_tiles.py's only module-scoped fixture (`archive`) returns immutable
  `bytes` (tests copy it into a `bytearray` before changing it), so running it once per worker is safe.
- test_restore.py's slow tests now spread over workers; the slowest single test is 45-54 s, which
  is the new floor. CLAUDE.md gate line: `--dist loadfile` replaced by `--dist load`. No file split needed.
