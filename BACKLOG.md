# Backlog

## Incoming
<!-- The user adds anything here, in any form. Claude empties it at every triage. -->

## Milestones
<!-- Living roadmap (seeded from plans/archive/20261209_2057_initial-specs/10-roadmap.md). Order = priority. -->
<!-- Agreed order (2026-12-14): Fixes + m18 in parallel, then m20 + m19, then m16 + m17 (both shipped), m15 last. One release per milestone. Review-screen fixes (loupe, slider, render status, face-box undo) are done inside m16. -->

<!-- Night run (user 2026-12-17): after the weekly token reset, work this queue top to bottom unattended; each milestone is gated, released to dev and promoted to main on its own. Items that need the user's hardware, data, accounts or a product decision stay in Later. -->

### m31-orientation-auto — both orientation models in the image, a benchmark picks one · status: built on feature/m31-orientation-auto, not released
- [x] both models required in the image; 10 public-domain/CC0 benchmark photos shipped with SOURCES.md
- [x] benchmark job at first start (v2 under 1 s per photo, else v1), re-run from Settings; choice auto/v1/v2 sticks; `IMMASCAN_ORIENTATION` wins
- [x] Settings > General "Orientation model" block (EN/TR, help tooltip); photos already cut keep their rotation
- [ ] user look at milestone exit: the numbers on the user's own hardware (and a Pi 5)

### m25-restore-presets — distinct presets and Pi speed · status: shipped v1.21.0; open: the user sign-off items below
- [ ] Review tools (needs the user's sign-off at milestone exit): m24 replaced the m23 design's Instagram-like Tone / Local contrast / Strength / Advanced tool row (one tool open at a time) with the existing Review tabs plus icons (DECISIONS, m24); build that row if the user still wants it
- [ ] preset strip thumbnails (the photo drawn in each preset, from m23's design): still name buttons after m25, waiting for the tool-row sign-off above (their look belongs to it); cost is no longer the obstacle: `GET /colour/presets` already renders the five looks on a ~150 kpx copy (~0.6 s on x86), so thumbnails could be served from it; a keyboard way to preview a preset without applying it (m24 peek is pointer-only)
- [ ] user look at milestone exit: Strong colour cast now also takes a scene's own tint, and Dark's milder lift on the real dark scans (numbers in reports/20261217_0727_presets; no contact sheets were made unattended); whether automatic restoration should pick Dark for dark prints again (still Faded colour, user 2026-12-14)

## Fixes
<!-- bugs and small changes that are not worth a milestone; each ships as a fix -->
- Release workflow: the `latest` retag job on a push to main fails when the tag's image build has not finished yet (every release since at least v1.22.0 when tag and main are pushed together; re-run fixes it). Make the job wait for the tag build (needs/poll) or push main only after the tag build is green.
- Orientation benchmark (v1.24.0 review nits): a malformed stored `orientation_benchmark` setting would fail Settings and every cut (fall back to v1 instead); a failed benchmark re-queues at every start and shows only in Jobs; the pick rests on one timing run (host load can double v2's time); Settings shows the API container's `IMMASCAN_ORIENTATION` while cuts use the worker's; `measure("v2")` docstring; a hardcoded ". " joins two translated strings.
- Gate speed: pytest on 6 workers with `--dist loadfile` gains only 1.65x because test_restore.py (22 of the 25 slowest tests, image rendering) stays on one worker; try `--dist load` (test_tiles.py's module fixture then runs once per worker) or split test_restore.py (test bench report 2026-12-17).

## Later
- Phone shots and other scans (was m29; user 2026-12-17: moved to Later, wants to think it over): perspective (keystone) correction, glare handling, HEIC (only with a permissively licensed decoder) and EXIF orientation; multi-page TIFF/PDF, very large files, original EXIF date as a date hint
- Desktop app (user 2026-12-15, maybe): plug-and-play installers for Windows, Linux and macOS built with Tauri (system webview, not Electron; small and light on RAM), reusing the Next.js UI with the Python API packaged as a sidecar (PyInstaller). Optional parts that download today (InsightFace weights, place packs, map regions, Epson files) may keep downloading in this version; the goal is install-and-run. Open points: USB scanning outside Linux needs WIA/TWAIN (Windows) and ImageCaptureCore (macOS), so a first version may ship eSCL Wi-Fi scanning and import only; exiftool stays a separate file next to the app (GPL, subprocess only); code signing (Apple developer account and notarization, a Windows certificate). The Docker image stays the server and Raspberry Pi install. Revisits the container-only decision.
- Orientation v2 (m15; since m31 a benchmark at first start picks v1 or v2 by time per photo): measure it on a Raspberry Pi 5 (does v2 stay under the 1 s limit there?) and on real scanned prints (v2 S: 93.2 / 92.3 % held-out vs v1 90.2 / 88.4, ~0.5 s per photo on x86); DINOv2 ViT-B/14 reached ~96 % on both (512 untouched test photos, 1,024 training photos) at ~3.3x S's cost (+91 MB): ship it only with an NFR-3 decision; not tried: an fp32 backbone, a grid finer than 4 x 4.
- Release: the arm64 image is built and smoke-tested under qemu here, not on a Pi; run `scripts/smoke.py` on real Pi hardware once.
- Measure split/orient/render timings and memory on a Raspberry Pi 5 (NFR-3); x86 reference: 2.6 s, 490 MB peak for a 300 dpi page with 2 prints.
- Faces: buffalo_s uses buffalo_l's 0.35 match cut-off; tune it on real photos (needs the user's photos).
- Export: verification against real SMB, FTPS (vsftpd/ProFTPD) and Immich servers.
- Multi-user support.
- Google Photos export (append-only scope; OAuth verification hassle for self-hosters).
- iCloud export (experimental, unofficial pyicloud upload).
- Other scanner brands: test matrix and brand notes.

- Duplicates: the Review compare view for two photos with different aspect ratios (m28 left it: `components/compare.tsx` and the Review page belonged to m23/m24 that night).
- mDNS discovery: a scanner that answers with the PTR record alone (no SRV/TXT in the same reply) is not listed, and on a multi-homed host the query leaves only through the default route; verify on a Pi with the host network (m28).
- Model runner image trim: built and smoke-tested on amd64 only; build the arm64 image once and run the same smoke test (m28).
- Printed border dates (m30): measured on synthetic prints only; check hint rate and wrong hints on the user's real lab prints and the time per photo on a Pi 5; options seen in the spike: a Latin recognition model for Turkish place text (İ, Ş, Ğ), camera date imprints inside the picture (orange seven-segment digits), scans of print backs (lab stamps), text on black borders, a backfill job for photos cut before m30.

## Debate
