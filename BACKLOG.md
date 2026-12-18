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

## Fixes
- mDNS (m33 re-review nit): labels decoded with errors="replace" can re-encode over 63 bytes (a hostile PTR with invalid UTF-8), which malforms the follow-up query for every PTR-only scanner in that packet; skip instances whose re-encoded label exceeds 63 bytes.
<!-- bugs and small changes that are not worth a milestone; each ships as a fix -->

## Later
- Phone shots and other scans (was m29; user 2026-12-17: moved to Later, wants to think it over): perspective (keystone) correction, glare handling, HEIC (only with a permissively licensed decoder) and EXIF orientation; multi-page TIFF/PDF, very large files, original EXIF date as a date hint
- Desktop app (user 2026-12-15, maybe): plug-and-play installers for Windows, Linux and macOS built with Tauri (system webview, not Electron; small and light on RAM), reusing the Next.js UI with the Python API packaged as a sidecar (PyInstaller). Optional parts that download today (InsightFace weights, place packs, map regions, Epson files) may keep downloading in this version; the goal is install-and-run. Open points: USB scanning outside Linux needs WIA/TWAIN (Windows) and ImageCaptureCore (macOS), so a first version may ship eSCL Wi-Fi scanning and import only; exiftool stays a separate file next to the app (GPL, subprocess only); code signing (Apple developer account and notarization, a Windows certificate). The Docker image stays the server and Raspberry Pi install. Revisits the container-only decision.
- Real Pi 5 (user 2026-12-18: replaced by the synthetic `scripts/pi_bench.py` run in m33, report reports/20261218_0450_m33-pi-bench/): capped x86 numbers only; peak memory about 320 MB, no OOM at 4 GB. A real Pi run stays optional; the first-start benchmark already falls back to v1 when v2 is slow.
- Faces: buffalo_s uses buffalo_l's 0.35 match cut-off; tune it on real photos (needs the user's photos).
- Export: verification against real SMB, FTPS (vsftpd/ProFTPD) and Immich servers.
- Multi-user support.
- Google Photos export (append-only scope; OAuth verification hassle for self-hosters).
- iCloud export (experimental, unofficial pyicloud upload).

- Model runner image trim: built and smoke-tested on amd64 only; build the arm64 image once and run the same smoke test. Blocked in m33: this host has no arm64 emulation (binfmt/qemu); registering it host-wide needs a privileged `tonistiigi/binfmt` run, waiting for the user's OK.
- Printed border dates (m30): measured on synthetic prints only; check hint rate and wrong hints on the user's real lab prints and the time per photo on a Pi 5; options seen in the spike: a Latin recognition model for Turkish place text (İ, Ş, Ğ), camera date imprints inside the picture (orange seven-segment digits), scans of print backs (lab stamps), text on black borders, a backfill job for photos cut before m30.

## Debate
