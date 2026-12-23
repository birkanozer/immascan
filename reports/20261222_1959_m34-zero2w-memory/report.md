# m34 t01: where the memory goes in the Pi Zero 2 W profile (2026-12-23)

Image `ghcr.io/birkanozer/immascan:v1.26.0`, `--platform=linux/amd64`, `--cpuset-cpus=0-3`, Zero cap
`--memory=320m --memory-swap=320m`. Host load was high for part of the run (another gate). Timings are
not valid. Memory figures are. Scripts and raw data are in this folder: `mem.py` + `run.sh` measure one
step per process, and VmHWM is reset before each phase (`/proc/self/clear_refs` 5), so every phase has its
own peak. Raw output is in `results.jsonl`. `fs.py` samples the real container from the host (per-process
RSS from /proc, cgroup memory.current/stat/events): `fs-*.txt` and `fs-*.jsonl`. `fork.py` runs the
fork experiment (`fork-results.jsonl`). The page is `pi_bench.make_page`: A4, 300 dpi, two prints.

## Verdict first

- **First start fails at 320 MB: `memory.events` oom_kill = 2.** The orientation benchmark is killed
  (pool worker at 210 MB RSS) and so is the split of the page (pool worker at 193 MB RSS). Both jobs
  read `worker_crashed`, and `/api/health` stays fine. Every kill is anon memory: at the kill the cgroup
  held 298-308 MB anon and 0-3 MB file. Page cache plays no part.
- Uncapped, the container peaks at **652 MB**, of which the one pool worker is 558 MB RSS / 488 MB anon.
  The persistent worker keeps every ONNX session it ever loaded (`@cache`), and the heap does not
  shrink.
- The env-only levers do not change the verdict. With MALLOC_ARENA_MAX=2, the mmap/trim thresholds,
  VIPS_CONCURRENCY=1 and IMMASCAN_ORIENTATION=v1, the result is still oom_kill = 2 (`fs-env-cap.txt`).
  The benchmark is queued whatever IMMASCAN_ORIENTATION says.
- **Each step alone fits under 320 MB in its own fresh process.** That includes render, which sits
  exactly at the cap. The container does not fit, because the job worker shares the cap with about
  158 MB of fixed processes, and a worker that has only imported the app already holds about 103 MB of
  anon memory.

## The fixed part of the container (capped run, at the cgroup peak)

| process | RSS MB | anon MB | note |
|---|---|---|---|
| uvicorn API (imports the whole app) | 157 | 112 | spikes to 221 / 176 at setup and login: argon2 default memory_cost of 64 MiB |
| forkserver | 32 | 22 | Python 3.14 default start method; preloads only `__main__` |
| multiprocessing resource tracker | 17 | 11 | |
| docker healthcheck probe (`python -c urllib...`) | 26-32 | 13 | starts every 30 s and lives about 1 s |
| **sum** | | **~158** (222 during a login) | |

That leaves 320 - 158 = **~160 MB of anon for the job worker, with no margin**.

## Job worker: imports (MB, fresh interpreter, in import order)

| import | RSS | anon |
|---|---|---|
| python | 16 | 10 |
| numpy | +15 | +10 |
| cv2 | +13 | +3 |
| pyvips | +8 | +3 |
| fastapi (+pydantic, starlette) | +27 | +19 |
| sqlalchemy | +15 | +14 |
| alembic | +8 | +7 |
| paramiko (+cryptography, nacl, bcrypt) | +18 | +13 |
| smbclient | +4 | +3 |
| immascan_api own modules | +21 | +20 |
| **`immascan_api.split`, what a split job unpickles** | **122** | **86** |
| + `immascan_api.main` (every handler) | 146 | 103 |
| onnxruntime (imported lazily) | +11..17 | +6 |

## Per step (each in its own fresh process; MB of RSS; "+" is the phase's peak over the RSS before it)

| step | capped peak | uncapped peak | breakdown |
|---|---|---|---|
| split (+orient v1, as `apply_rects` does) | 272 | 293 | preview +20..29 (retains 26); **detect +126..136, retains 94..104**; cut + 1600 px preview ~0; ORT import +11..13; v1 session +8..9; orient 2 photos +19..20 |
| render job (process + DINOv2 vector) | **320 (at the cap)** | 364 | `restore.process` **+146..149** (of which ~110 MB is NumPy in `auto_colour`/`stats`/`global_colour` on the full-resolution 1457x1166 photo, per tracemalloc); DINOv2 session +43..52; embed +49..63 |
| orient v1 | 255 | 237 | session +24, 2 photos +66..67 (CPU arena) |
| orient v2 | 265 | 315 | session (head + DINOv2) +44..47, 2 photos +90..112 |
| OCR | 254 | 235 | det + rec sessions +46, read +38..46 (arena already off) |
| first-start benchmark v1 | 212 | 188 | +48 |
| first-start benchmark v2 | 301 | 254 | **+137** (ms per photo here: 837) |
| **one persistent worker: bench v1, bench v2, split, render, OCR** | **killed** | **533** | every session stays cached and the heap only grows |

Detect works on an 826x1169 preview (100 dpi). A float32 Lab copy of that is only 11.6 MB. The peak
comes from the fine gutter split at 200 dpi, which runs on every component: per print, tracemalloc shows
`_split_fine` up to 51 MB, `_split` up to 41 MB, `_solid` up to 22 MB and `_fit` 7 MB. These are
pixel-point lists (`np.argwhere`, so Nx2 int64, then float32/float64 copies) on top of the region. The
rest comes from `_background` (31 MB of float temporaries).

## First-start timeline (uncapped, `fs-base-nocap.txt`; capped in brackets)

- 0 s: container start. The lifespan runs migrations, `exports.provision`, `queue_missing_renders`,
  `queue_retile` and `queue_first_benchmark`, then starts the dispatcher, the face-runner follow thread
  and `cleanup.daily`. No place packs and no other jobs at first start.
- 8.7 s: health OK (API at 157 RSS). Setup and login take the API to 221 RSS for a moment (argon2).
- 9.1 s: the `orientation_benchmark` job starts. The forkserver and the resource tracker come up with the
  first job. Done at 41.2 s on x86; v2 was picked here because it averaged under 1 s. [Capped: killed
  at 13.1 s.]
- 44 s: page import. `import` takes 0.5 s, then `scan_split` runs 45.0 to 51.8 s. [Capped: the import
  job passes, the split is killed at 19.9 s, and no photos result.]
- 51.8-56 s: 2x `photo_render`, 2x `photo_faces` (YuNet locally, no runner), 2x `photo_ocr`. The container
  peaks at 652 MB at 54.7 s.

## Lever effects (MB; measured on the step that OOMs)

| lever | effect |
|---|---|
| `MALLOC_ARENA_MAX=2` | persistent worker 533 → 495 (-38); split peak -18; preview retained -10 |
| `MALLOC_MMAP_THRESHOLD_=131072` + `MALLOC_TRIM_THRESHOLD_=131072` (with arena 2 and vips 1) | memory kept after detect drops from 94 to 38 (-56), but the detect peak stays the same (+122); worker 533 → 457 (-76) |
| `VIPS_CONCURRENCY=1` | preview -10..-12; worker 533 → 503 (-30); render peak unchanged |
| pyvips cache cap | already 0: `imaging.py` calls `pyvips.cache_set_max(0)`, so this lever has nothing left to give |
| ORT `enable_cpu_mem_arena=False` (+ mem pattern off) and 1 intra-op thread | worker 533 → 448 (-85); v1 run +67 → +52 (-15); v2 benchmark +137 → +106 (-31, with arena 2); embed +50 → +37 |
| drop the cached sessions + `gc` + `malloc_trim(0)` after each job | worker 533 → 382 (-151); between jobs the worker falls back to 177-260 RSS |
| all four above | worker 340 peak; with the mmap thresholds added, 331 (anon 153 at the end). The process still runs over budget, because the peaks are the steps' own working sets |
| no onnxruntime in the split worker | ORT import 6 anon (11-17 RSS), plus the v1 session (+9..24) and its run (+19..67): ~40-100 RSS. Only possible if orientation moves out of `apply_rects` |
| split detection on a smaller preview | 75 dpi: detect peak -10; 50 dpi: -19 (+108). **Not the hog.** |
| fine gutter split at `SPLIT_DPI` 150 / 100 (instead of 200) | detect peak +122 → +101 / +85; at 100 dpi with a 50 dpi preview: **+59**. Two prints still found, but these prints do not touch, and the code comment says gutters are too faint at 100 dpi. This is a quality risk. |
| low-mem features off: no first-start benchmark (v1 only), no OCR, no DINOv2 vector at render | removes bench v2 +137 (the first kill), OCR +46 sessions +46 read, and the render's +46 session +50 embed |
| **fork the job worker from the app-loaded parent (`gc.freeze()` + `os.fork`) instead of a fresh interpreter** | split+v1, then render (no embed), under 320: the fresh-interpreter child is **OOM-killed**; the forked child **passes** with the cgroup peaking at 283. At the end the child's private dirty memory is 74 MB and 84 MB is still shared. Inferred, not measured: it would also need no forkserver or resource tracker (-33 anon). Not measured: the API's own threads (fork in a threaded process is a deadlock risk) |
| argon2 `memory_cost` | the API's 64 MiB spike at setup and login. Lowering it in low-mem mode (for example 19 MiB, the OWASP argon2id minimum) is a security trade-off |

## What gets split, render, orientation and first start under 320 MB with a margin

Budget: about 158 MB is fixed. A worker started as a fresh interpreter holds about 103 MB of anon
before it does anything. That leaves **~59 MB for the largest working set, with zero margin**. Even after
every lever, detect needs ≥59 MB and render ≥110 MB. So **the levers listed in BACKLOG for t02 are not
enough on their own**, and with a fresh-interpreter worker they cannot be.

Recommended set:
1. **Low-memory mode (t02):** orientation v1 with no first-start benchmark; OCR off; the render's
   DINOv2 vector off (duplicates by hashes only), or loaded lean and dropped after the job. ORT sessions
   lean (arena and mem pattern off, 1 thread) and dropped after each job, followed by `gc` and
   `malloc_trim`. Set `MALLOC_ARENA_MAX=2`, `MALLOC_MMAP_THRESHOLD_=131072`,
   `MALLOC_TRIM_THRESHOLD_=131072` and `VIPS_CONCURRENCY=1` in the image or compose environment.
2. **Stop holding a second copy of the app's imports.** Fork the job worker from the loaded app (with
   `gc.freeze()`) instead of the forkserver's fresh interpreter. Measured: that alone turns an OOM into
   a pass at a 283 MB peak. The alternative is a much lighter worker import (lazy paramiko/smbclient/
   alembic: -23 anon; not enough by itself). The threads in the API process need a careful look first.
3. **Working-set cuts in code (t03, redefined):**
   - Detect: the fine split runs on 200 dpi point lists. Keep it on masks or float32, or lower
     `SPLIT_DPI` in low-mem mode. Lowering it measured +122 → +85 MB, and to +59 with a 50 dpi preview.
     A smaller preview alone saves only 19 MB.
   - Render: `auto_colour`/`stats`/`global_colour` use ~110 MB of NumPy on the full-resolution photo.
     Work on the stats copy or a ~1 Mpx thumbnail instead.
4. Optional: a lower argon2 memory_cost in low-mem mode (removes the 64 MB login spike) and a lighter
   healthcheck probe (13 anon / 26-32 RSS every 30 s).

Estimate with 1-3 (not measured as a whole): API 112 + probe 13 + forked worker private ~30-75 +
largest working set ≤60 = **~215-260 MB**, which leaves a 60-100 MB margin.

**Is t03 needed?** Yes. Not for the reason BACKLOG gives: a smaller split preview is worth only 19 MB.
What is needed is the detect working set (fine split, about 120 MB) and the render's full-resolution
NumPy stats (about 110 MB). Without those cuts and the shared-import worker, the pass criterion cannot be
met at 320 MB.

## Caveats

- amd64, not arm64. Allocator and library sizes differ somewhat on aarch64. Not measured on a real Zero.
- On this host the shared-library file pages were already in the page cache, charged to other cgroups,
  so the container's `file` stayed at 0-3 MB. On a real Pi the RssFile pages, about 36-60 MB per process
  and shared between processes, would be charged to the container. They are reclaimable, but under
  pressure they turn into thrashing.
- Only the synthetic two-print 300 dpi A4 page was tested. Detect and render memory scale with dpi and
  print size: a 600 dpi scan is roughly 4x the pixels.
- The 50 dpi preview / 100 dpi fine split runs found both prints, but the prints in the test page do not
  touch, so gutter quality at the lower dpi is untested.
- The fork experiment used a stand-in parent (`import immascan_api.main`), not uvicorn with its threads.
