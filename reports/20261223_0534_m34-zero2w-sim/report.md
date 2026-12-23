# m34: ImmaScan in the memory of a Raspberry Pi Zero 2 W (2026-12-23)

**Simulated on an amd64 PC, not run on a real board.** The image runs as `deploy/compose.yaml` starts it, on
an empty data volume, with `--memory=320m --memory-swap=320m` (512 MB minus the GPU's share, the OS and
Docker; swap off) and four CPUs. Speed is not simulated: the seconds in the raw output mean nothing.

    python3 scripts/pi_bench.py --app IMAGE [--mem MB] [--auto-colour] [--dust] [--review] [--pages 9]

One run: set a password, log in, first-start jobs, import A4 pages at 300 dpi with two prints each, split, cut,
orientation, render, faces, and another login during every job it sees running. PASS = the kernel killed nothing
(`memory.events` oom_kill 0), every job is done, all photos are there and the job zygote runs.

## Result

| version | scenario | cap MB | verdict | oom_kill | anon peak MB | cgroup peak MB | not done |
|---|---|---|---|---|---|---|---|
| v1.26.0 | 1 page, colour | 320 | FAIL | 2 | 315 | 320 | orientation_benchmark, scan_split |
| low-memory mode alone (t02) | 1 page, colour | 320 | FAIL | 1 | 314 | 320 | scan_split |
| **m34** | 1 page | 320 | PASS | 0 | 245 | 275 |  |
| **m34** | 1 page, colour | 320 | PASS | 0 | 255 | 289 |  |
| **m34** | 1 page, colour, dust | 320 | PASS | 0 | 267 | 300 |  |
| **m34** | 1 page, colour, printed dates on | 320 | PASS | 0 | 255 | 297 |  |
| **m34** | 9 pages, colour: 54 jobs | 320 | PASS | 0 | 267 | 320 |  |
| m34 before the last dust cut | 1 page at 600 dpi, colour, dust | 320 | FAIL | 1 | 301 | 320 | photo_dust |
| **m34** | 1 page at 600 dpi, colour, dust | 320 | PASS | 0 | 272 | 320 |  |

Per job kind in the soak (container's anon peak while it ran): import 242, scan_split 236, photo_render 267, photo_faces 252 MB; 54 jobs, 30 logins.

**Runs above this line had no face on the page**, so SFace never ran in them. The next ones have one print with a
face per page, and `--review` adds what a user does in Review (see below):

| version | scenario | cap MB | verdict | oom_kill | anon peak MB | not done |
|---|---|---|---|---|---|---|
| m34 before the last fixes (298c77f) | 1 page, face | 320 | FAIL | 1 | 316 | photo_faces |
| m34 before the last fixes | 1 page, colour, Review (no face on the page) | 320 | FAIL | 1 | 315 | the API was killed at the first drawn face box |
| **m34** | 1 page, face, colour, dust, Review, export | 320 | PASS | 0 | 288 |  |
| **m34** | 9 pages, 9 faces, colour: 54 jobs, 52 logins | 320 | PASS | 0 | 268 |  |

Per job kind in this soak: import 241, scan_split 243, photo_render 268, photo_faces 259 MB.

"Anon peak" is memory the kernel cannot drop (sampled every 20 ms); the cgroup peak also holds file cache.

## What it took

| step | private memory of the job before | after | how |
|---|---|---|---|
| split | 169 MB | 87 MB | detection works through the page in parts; decoded pages lie in a file |
| render with automatic colour | 174 MB | 102-123 MB | colour statistics in parts; what is left is the picture vector (DINOv2) |
| faces | 160-168 MB | 100 MB | searched at 1120 px instead of 1600 (low-memory mode only) |
| find dust | 154 MB | 73 MB | in parts; at most 2000 px (low-memory mode only) |

- **Jobs are forked from a zygote.** A pool worker imports the app a second time (about 100 MB).
- **A login and a heavy job take turns** (`lowmem.turn`). argon2 takes 64 MB, which is not lowered. A login
  waits for the running job, 50 s at most, then goes ahead.
- **The cuts that apply to every machine do not change the result.** Split rectangles (touching prints
  included), colour settings, renders and dust masks were compared with the code before: identical.

## A login during a job

It works because the login **waits**, not because both fit: a render brings the container to about 267 MB, and
argon2's 64 MB on top does not go into 320. Before they took turns, a login during the split got the job killed, and in
one run the API after it. After 50 s a waiting login goes ahead, so a job that runs longer brings this back. That can
happen on a real board: the 2026-12-19 estimates for a Zero 2 W are up to 23 s for printed dates and 29 s for one photo
with orientation v2, and they were made before this mode's single model thread.

## Review: requests that decode a photo in the API process

A job's memory goes with its process; what a request loads stays in the API. So in low-memory mode these requests take
their turn as a job does, and give everything back (`auth.room`). Container's anon memory during each, most of 2 to 4 calls:

| request | loads | kept before | nothing else running | time |
|---|---|---|---|---|
| GET colour/presets, colour/auto, POST colour/lut | the measuring copy | 2 copies, 12-48 MB each | 209, 228, 174 MB | 3.4, 2.4, 0.2 s |
| POST colour/preview | that and a preview-size copy | also 2 of 6-12 MB | 185 MB | 2.1 s |
| POST a face box; PATCH a moved one | the render, YuNet, SFace | both models, ~95 MB | 236 MB (303 with OpenCV's SFace) | 1.4 s |
| GET, PUT dustmask | the mask | nothing | not a turn: 3 MB for a 10x15 cm print at 300 dpi, 13 at 600, ~40 for a whole A4 page at 600 | |
| GET a photo's preview or thumbnail | a small JPEG | nothing | not a turn | |

No other route decodes a photo or loads a model (searched by hand for every place that opens a picture or a session);
scans, imports, cuts, dust, faces, dates and exports do it in jobs.

- **What stays:** the API rests at about 172 MB after Review work instead of ~150 (ONNX Runtime, heap). 200 requests in
  a row did not add to that. A render next to it then peaks at 278-288 MB, so the margin is about 30 MB.
- **The wait:** 0 to 9 s behind a render on a busy PC; a Zero 2 W was estimated at 4 to 9 times slower per core, so a
  wait can be tens of seconds there. After 10 s the API answers 503 `app_busy`. The web repeats colour queries by itself
  (Advanced shows that it is loading, the picture keeps its last look until then); a face box keeps its draft and shows
  the message. Read in the code and unit-tested, not tried in a browser.
- Each colour request measures the photo again, as no copy is kept; the fitted settings (a few hundred bytes) are.
- **SFace** takes ~120 MB to load in OpenCV, on top of ~70 that YuNet keeps after a detection. In the mode YuNet goes
  first and SFace runs in ONNX Runtime (~70 MB); the vectors agree to 4e-7.
- **Exports** take a turn per photo while the file is made, not while it uploads: 252 MB.

## What does not fit

- **MI-GAN** (larger dust and scratch defects): one run takes 353 MB of its own, with the lean session options.
  It is off in low-memory mode and Telea fills those defects, so the dust runs above do **not** contain it. It
  would take a smaller model or a board with 1 GB or more.
- **A container with the mode off needs about 750 MB**, because its worker keeps every model it has loaded, and
  about 1010 MB once MI-GAN runs:

| version | scenario | cap MB | verdict | oom_kill | anon peak MB | cgroup peak MB | not done |
|---|---|---|---|---|---|---|---|
| v1.27.0 | 1 page, colour | 640 | FAIL | 2 | 635 | 640 | photo_faces, photo_ocr, photo_render |
| m34, mode forced off | 1 page, colour | 640 | FAIL | 1 | 632 | 640 | photo_faces |
| v1.27.0 | 1 page, colour, dust (MI-GAN) | 1024 | PASS | 0 | 1009 | 1024 |  |
| m34, mode off | 1 page, colour, dust (MI-GAN) | 1024 | FAIL | 1 | 1013 | 1024 | photo_render |

  640 MB is what the 2026-12-19 simulation gave a Pi 3B+. Its "391 of 640 MB, no OOM" measured each step in a
  fresh process, not the running container. That failure was there before m34. At 1024 MB
  with MI-GAN both versions are at the cap (1009 and 1013 MB, one run each; a run with more room was not made). So
  the mode turns itself on at 1024 MB or less, not under 768 MB as first planned: a 1 GB board needs no setting.

## Also checked

- **`docker stop` during a split and during a render** (320 MB): the running job finished, the container exited with 0
  after 9.6 s and 4.6 s (busy PC; the grace period is 30 s), the queued jobs ran after the restart, oom_kill 0.
- **A disc index** (m35) ran through the zygote at 320 MB: the Rust indexer listed the file of a small made-up disc image.
- **arm64 under qemu** (the v1.27.0 arm64 image with this code; import only): the app imports, the thread count is
  that of a bare Python there (2, one is qemu's; 1 on amd64), and a zygote child runs a job.
- **The harness still fails when it should**: v1.26.0 above, and the log check for the zygote.
- The soak and the runs without dust used the image before the last change (the dust search at 2000 px).

## Limits of this simulation

- A cap on a PC is not a Zero 2 W: arm64 libraries have other sizes, the kernel and SD card behave differently, and
  library pages already in the PC's cache are not charged to the container.
- Not measured: speed in low-memory mode, choosing orientation v2 by hand and its benchmark in 320 MB, a USB scan.
- Not run under the cap: cutting again, TIFF exports, embedding all faces again (it now takes a turn), tagging many
  faces of a known person.
- The quality of what the mode changes (Telea instead of MI-GAN, faces at 1120 px, dust at 2000 px) was not compared on
  photos.
- The 600 dpi and printed-dates rows used throw-away copies of the harness (page scaled by 2; the setting switched on),
  and the comparison with the old code and the memory per job used throw-away scripts: the command above does not
  repeat them.
