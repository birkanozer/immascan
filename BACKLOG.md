# Backlog

## Incoming
<!-- The user adds anything here, in any form. Claude empties it at every triage. -->

## Milestones

### m31-orientation-auto — both orientation models in the image, a benchmark picks one · status: shipped v1.24.0 (lab-immascan picked v2: 9.8 vs 400 ms); open: the user look below
- [x] both models required in the image; 10 public-domain/CC0 benchmark photos shipped with SOURCES.md
- [x] benchmark job at first start (v2 under 1 s per photo, else v1), re-run from Settings; choice auto/v1/v2 sticks; `IMMASCAN_ORIENTATION` wins
- [x] Settings > General "Orientation model" block (EN/TR, help tooltip); photos already cut keep their rotation
- [ ] user look at milestone exit: the numbers on the user's own hardware (and a Pi 5)

### m25-restore-presets — distinct presets and Pi speed · status: shipped v1.21.0; open: the user sign-off items below
- [x] Review tools: the user signed off the m24 tool row (existing tabs with icons) on 2026-12-18; the design's Tone / Local contrast / Strength / Advanced row is not built
- [x] preset strip thumbnails: dropped (user 2026-12-18: not needed)
- [ ] user test pending (user 2026-12-18: will test and report): Strong colour cast now also takes a scene's own tint, and Dark's milder lift on the real dark scans (numbers in reports/20261217_0727_presets; no contact sheets were made unattended); whether automatic restoration should pick Dark for dark prints again (still Faded colour, user 2026-12-14)

### m34-zero-2w — run on a Raspberry Pi Zero 2 W (512 MB) · status: planned (user 2026-12-20: later)
Simulation (reports/20261219_1507_pi-sim/) shows the split and the first start run out of memory at ~320 MB usable; our processes peak near 390 MB, so about 70-100 MB must go. Speed is acceptable (split 4-9 s per page).
- [ ] t01 measure where the memory goes (Python, OpenCV, pyvips, onnxruntime sessions, per step) in the Zero 2 W profile
- [ ] t02 low-memory mode, on by itself under 1 GB RAM (env override): orientation v1 without the first-start benchmark; printed-date OCR off by default (can be turned on); model sessions released after each job, onnxruntime arena off and one thread; pyvips cache capped; `MALLOC_ARENA_MAX=2`
- [ ] t03 if t02 is not enough: split detection on a smaller preview
- [ ] t04 re-run the Zero 2 W simulation without swap (pass = no OOM in split, render, orientation and first start); README platform support: Zero 2 W with the limits (one USB port: OTG and powered hub for USB scanners; face model runner off)
Not in scope: swap/zram on the host (a user's OS choice; may be mentioned in the README).

## Fixes
- Orientation first-start benchmark (Pi simulation 2026-12-19): on Pi 4 / 3B+ class CPUs it runs v2 on all 10 photos and blocks the only worker 45-215 s before picking v1; stop as soon as v2's running mean is clearly over the 1 s limit (e.g. after 2 photos over 2 s).
- README platform support: say the Pi Zero 2 W (512 MB) is not supported (split runs out of memory) and Pi 4 with 2 GB or more is the minimum; mention v2 is only picked on Pi 5-class CPUs.
- mDNS (m33 re-review nit): labels decoded with errors="replace" can re-encode over 63 bytes (a hostile PTR with invalid UTF-8), which malforms the follow-up query for every PTR-only scanner in that packet; skip instances whose re-encoded label exceeds 63 bytes.
<!-- bugs and small changes that are not worth a milestone; each ships as a fix -->

## Later
- Phone shots and other scans (was m29; user 2026-12-17: moved to Later, wants to think it over): perspective (keystone) correction, glare handling, HEIC (only with a permissively licensed decoder) and EXIF orientation; multi-page TIFF/PDF, very large files, original EXIF date as a date hint
- Desktop app (user 2026-12-15, maybe): plug-and-play installers for Windows, Linux and macOS built with Tauri (system webview, not Electron; small and light on RAM), reusing the Next.js UI with the Python API packaged as a sidecar (PyInstaller). Optional parts that download today (InsightFace weights, place packs, map regions, Epson files) may keep downloading in this version; the goal is install-and-run. Open points: USB scanning outside Linux needs WIA/TWAIN (Windows) and ImageCaptureCore (macOS), so a first version may ship eSCL Wi-Fi scanning and import only; exiftool stays a separate file next to the app (GPL, subprocess only); code signing (Apple developer account and notarization, a Windows certificate). The Docker image stays the server and Raspberry Pi install. Revisits the container-only decision.
- Real Pi hardware (optional): simulated 2026-12-19 with calibrated CPU quotas and RAM caps for Pi 5, Pi 4B, Pi 3B+ and Zero 2 W (reports/20261219_1507_pi-sim/); the arm64 core and model-runner images pass their smoke tests under qemu. A real board would settle Pi 5's v1/v2 pick.
- Faces: buffalo_s uses buffalo_l's 0.35 match cut-off; tune it on real photos (needs the user's photos).
- Export: verification against real SMB, FTPS (vsftpd/ProFTPD) and Immich servers.
- Multi-user support.
- Google Photos export (append-only scope; OAuth verification hassle for self-hosters).
- iCloud export (experimental, unofficial pyicloud upload).

- Printed border dates (m30): measured on synthetic prints only; check hint rate and wrong hints on the user's real lab prints and the time per photo on a Pi 5; options seen in the spike: a Latin recognition model for Turkish place text (İ, Ş, Ğ), camera date imprints inside the picture (orange seven-segment digits), scans of print backs (lab stamps), text on black borders, a backfill job for photos cut before m30.

## Debate
