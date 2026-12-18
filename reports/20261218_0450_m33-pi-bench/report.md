# Synthetic Pi 5 benchmark (m33)

The user chose a synthetic measurement in containers over a real Raspberry Pi 5 (2026-12-18).

## Method

`scripts/pi_bench.py` runs inside the amd64 core image (m33 tree) under `--cpuset-cpus=0-3`, once with
`--memory=8g --memory-swap=8g` and once with `--memory=4g --memory-swap=4g`. The page is a 300 dpi A4 made
from two public-domain photos of `orientation_bench`. Each step runs in its own process; peak RSS per step.

## Results (capped x86, not Pi speed)

| step, per photo | 8 GB time | 8 GB peak RSS | 4 GB time | 4 GB peak RSS |
|---|---|---|---|---|
| split of the page (2 prints) | 1.03 s | 287 MB | 1.1 s | 285 MB |
| orientation v1 (first call) | 64 ms (125) | 230 MB | 67 ms (139) | 229 MB |
| orientation v2 (first call) | 464 ms (540) | 317 MB | 455 ms (623) | 320 MB |
| render (2 photos) | 777 / 507 ms | 267 MB | 877 / 476 ms | 269 MB |
| printed-date OCR (first call) | 316 ms (442) | 233 MB | 325 ms (487) | 232 MB |

No OOM kill at either cap; the whole container peaked near 300 MB. Repeat runs vary by 10-20 %.

## Reading

- Memory transfers to a Pi: about 320 MB peak, far below a 4 GB Pi 5.
- Times do not transfer: a Pi 5 core is several times slower than this host's. v2 may cross the 1 s
  limit on a Pi; the first-start benchmark then picks v1 by itself.
- Not done: the arm64 model-runner build and smoke test (the host has no arm64 emulation; needs the
  user's OK for a privileged binfmt registration).
