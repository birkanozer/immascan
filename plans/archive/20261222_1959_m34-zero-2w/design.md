# m34-zero-2w — design

Goal: ImmaScan runs on a Raspberry Pi Zero 2 W (512 MB; ~320 MB usable for the container with swap
off): split, render, orientation and the first start without an OOM kill, in the simulated Zero 2 W
profile (`scripts/pi_bench.py --sim`, amd64, `--memory=320m --memory-swap=320m`).

## What t01 measured (reports/20261222_1959_m34-zero2w-memory/report.md)

- v1.26.0 at 320 MB: `memory.events` oom_kill = 2 at first start (orientation benchmark, then the
  split), all anon memory.
- ~158 MB fixed before any job (API 112, forkserver 22, resource tracker 11, healthcheck probe 13),
  plus a 64 MB argon2 spike at setup/login. A fresh job worker holds ~103 MB after its imports.
- Step working sets: detect +126 (fine gutter split at 200 dpi, point lists), render +146 (full
  resolution NumPy colour stats ~110), DINOv2 session +46 and vector +50, benchmark v2 +137.
- Env and session levers alone (malloc arena/thresholds, VIPS_CONCURRENCY=1, ORT arena off + 1 thread,
  sessions dropped + malloc_trim) still OOM; a job worker forked from the loaded app passed (283 MB).
- A smaller split preview saves only 19 MB: not the hog (t03 redefined).

## Approach (rulings R7-R14 in the ledger; DECISIONS lines at ship)

1. Verification harness first (t04's tool): a container scenario in `pi_bench.py --sim` that runs the
   real app (first start, setup + login, import, split, render, a login during a job) under the cap
   and judges by `memory.events` oom_kill and job outcomes. It must fail on v1.26.0.
2. Low-memory mode (t02), on by itself when min(cgroup memory.max, MemTotal) <= 1024 MiB (for a while 768; the container without the mode was OOM-killed at 640 MB), env override:
   defaults only (an explicit setting wins): orientation v1 without the benchmark; printed-date OCR
   off; ONNX sessions lean and released after each job; DINOv2 at render lean and dropped; malloc
   and libvips settings; the job worker forked from a zygote made at process start (before threads
   and native pools), one child per job. Default (> 1024 MiB) path unchanged.
3. Working-set cuts (t03): output-identical changes in detect and render for everyone;
   output-changing ones (lower split dpi, subsampled stats) only in low-memory mode, only with a
   touching-prints test, else skipped.
4. Final simulation + arm64 smoke + README (t04). A pass near the cap is "simulated, thin margin".

Not done: argon2 cost lowered (a security trade-off nobody asked for: documented instead), swap/zram
on the host (the user's OS choice), real Zero hardware.
