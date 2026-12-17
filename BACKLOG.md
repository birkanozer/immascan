# Backlog

## Incoming
<!-- The user adds anything here, in any form. Claude empties it at every triage. -->

## Milestones
<!-- Living roadmap (seeded from plans/archive/20261209_2057_initial-specs/10-roadmap.md). Order = priority. -->
<!-- Agreed order (2026-12-14): Fixes + m18 in parallel, then m20 + m19, then m16 + m17 (both shipped), m15 last. One release per milestone. Review-screen fixes (loupe, slider, render status, face-box undo) are done inside m16. -->

<!-- Night run (user 2026-12-17): after the weekly token reset, work this queue top to bottom unattended; each milestone is gated, released to dev and promoted to main on its own. Items that need the user's hardware, data, accounts or a product decision stay in Later. -->

### m25-restore-presets — distinct presets and Pi speed · status: planned
- [ ] Strong colour cast and Dark made measurably distinct from Faded on the synthetic + licensed set ; if not clearly distinct, hide them from the preset lists but keep the names valid (user 2026-12-17: photos already on them keep working, nothing deleted); "same as X" when two presets look alike on a photo; yellowed colour portrait not taken for Sepia; kept-tone clipping and preview edge misses (Later "Restoration presets")
- [ ] each local-contrast preview decodes the whole master on the server (restore.py colour_preview): fetch strength 100 once and blend strength in the browser (m23 final review)
- [ ] store colour parameters / LUT for speed on a Pi; re-tile masters cut before v0.8.0
- [ ] Review tools (needs the user's sign-off at milestone exit): m24 replaced the m23 design's Instagram-like Tone / Local contrast / Strength / Advanced tool row (one tool open at a time) with the existing Review tabs plus icons (DECISIONS, m24); build that row if the user still wants it
- [ ] preset strip thumbnails (the photo drawn in each preset, from m23's design): m24 ships name buttons, since each thumbnail costs a colour-table fit per preset per photo on the server; add once LUTs are stored (item above); a keyboard way to preview a preset without applying it (m24 peek is pointer-only)

### m27-ops-polish — jobs, lists, theme, e2e, proxy · status: planned
- [ ] Jobs screen paging and filter; Review beyond the first 200 photos; progress reporting from the remaining job handlers
- [ ] Settings help as tooltips only (user 2026-12-17): an (i) next to each setting shows its explanation on hover/tap/focus, the hint lines go (replaces the m17 hint-line ruling); manual dark mode switch; e2e in Turkish and a failed-export path; reverse-proxy example with TLS

### m30-ocr-dates — printed date/place text on borders · status: planned (only if time is left; permissive OCR model only)

## Fixes
<!-- bugs and small changes that are not worth a milestone; each ships as a fix -->
- Gate speed: pytest on 6 workers with `--dist loadfile` gains only 1.65x because test_restore.py (22 of the 25 slowest tests, image rendering) stays on one worker; try `--dist load` (test_tiles.py's module fixture then runs once per worker) or split test_restore.py (test bench report 2026-12-17).

## Later
- Phone shots and other scans (was m29; user 2026-12-17: moved to Later, wants to think it over): perspective (keystone) correction, glare handling, HEIC (only with a permissively licensed decoder) and EXIF orientation; multi-page TIFF/PDF, very large files, original EXIF date as a date hint
- Desktop app (user 2026-12-15, maybe): plug-and-play installers for Windows, Linux and macOS built with Tauri (system webview, not Electron; small and light on RAM), reusing the Next.js UI with the Python API packaged as a sidecar (PyInstaller). Optional parts that download today (InsightFace weights, place packs, map regions, Epson files) may keep downloading in this version; the goal is install-and-run. Open points: USB scanning outside Linux needs WIA/TWAIN (Windows) and ImageCaptureCore (macOS), so a first version may ship eSCL Wi-Fi scanning and import only; exiftool stays a separate file next to the app (GPL, subprocess only); code signing (Apple developer account and notarization, a Windows certificate). The Docker image stays the server and Raspberry Pi install. Revisits the container-only decision.
- Orientation v2 (m15): measure it on a Raspberry Pi 5 and on real scanned prints, then decide the default (v2 S: 93.2 / 92.3 % held-out vs v1 90.2 / 88.4, ~0.5 s per photo on x86); DINOv2 ViT-B/14 reached ~96 % on both (512 untouched test photos, 1,024 training photos) at ~3.3x S's cost (+91 MB): ship it only with an NFR-3 decision; not tried: an fp32 backbone, a grid finer than 4 x 4.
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

## Debate
