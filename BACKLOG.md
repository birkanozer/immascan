# Backlog

## Incoming
<!-- The user adds anything here, in any form. Claude empties it at every triage. -->

## Milestones
<!-- Living roadmap (seeded from plans/archive/20261209_2057_initial-specs/10-roadmap.md). Order = priority. -->
<!-- Agreed order (2026-12-14): Fixes + m18 in parallel, then m20 + m19, then m16 + m17 (both shipped), m15 last. One release per milestone. Review-screen fixes (loupe, slider, render status, face-box undo) are done inside m16. -->

<!-- Night run (user 2026-12-17): after the weekly token reset, work this queue top to bottom unattended; each milestone is gated, released to dev and promoted to main on its own. Items that need the user's hardware, data, accounts or a product decision stay in Later. -->

### m24-review-layout — unified Instagram-like Review (its own release, after m23) · status: planned (plans/20261216_2227_m23-compare-ab, t04)
- [ ] carried from the m23 final review (same files): turning local contrast on shows the old saved render on the right while the preview loads (review/page.tsx ~621); a photos poll in flight during a rotation can cache a wrongly rotated preview: cancel the photos query before the optimistic update (review/page.tsx ~440); the +N popover swallows Escape for the whole page while open by hover (compare.tsx ~327)
- [ ] reproduce the photo scrolling away at 390 px first; pinned photo asserted in Playwright; preset thumbnail strip (tap/hold); edit tool row; desktop same components

### fix batch 2 — after m23 ships · status: planned
- [ ] look pairing records two looks when the server resolves keep_tone after > 400 ms (v1.15.0 final review; since m23 it also feeds "Before last change" and the +N popover)
- [ ] e2e `scanners.spec.ts` "two scanners merge into one card": the merged card's Remove button stays disabled (removePath pending) for 15 s; seen twice on 2026-12-17, passed once
- [ ] photo delete: cancelled queued jobs show as failed rows in the Jobs view; show them as cancelled (v1.15.1 review)

### m25-restore-presets — distinct presets and Pi speed · status: planned
- [ ] Strong colour cast and Dark made measurably distinct from Faded on the synthetic + licensed set ; if not clearly distinct, hide them from the preset lists but keep the names valid (user 2026-12-17: photos already on them keep working, nothing deleted); "same as X" when two presets look alike on a photo; yellowed colour portrait not taken for Sepia; kept-tone clipping and preview edge misses (Later "Restoration presets")
- [ ] each local-contrast preview decodes the whole master on the server (restore.py colour_preview): fetch strength 100 once and blend strength in the browser (m23 final review)
- [ ] store colour parameters / LUT for speed on a Pi; re-tile masters cut before v0.8.0

### m26-export — export completeness · status: planned
- [ ] pre-provisioned target secrets via `*_FILE`; SFTP key authentication; target edit form; hint when the Folder target's `/export` is missing
- [ ] lossless export of the restored photo (TIFF with EXIF/XMP) and metadata on lossless master exports

### m27-ops-polish — jobs, lists, theme, e2e, proxy · status: planned
- [ ] Jobs screen paging and filter; Review beyond the first 200 photos; progress reporting from the remaining job handlers
- [ ] Settings help as tooltips only (user 2026-12-17): an (i) next to each setting shows its explanation on hover/tap/focus, the hint lines go (replaces the m17 hint-line ruling); manual dark mode switch; e2e in Turkish and a failed-export path; reverse-proxy example with TLS

### m28-faces-places-scanners — loose ends · status: planned
- [ ] runner re-key race; model runner image trim; nearest place prefers GeoNames class P; scanner repair offers the failing SANE way; mDNS discovery of network scanners
- [ ] duplicates: rotation-invariant hashes, compare view for different aspect ratios; offline map labels

### m29-import-phone — phone shots and other scans · status: planned
- [ ] perspective (keystone) correction, glare handling, HEIC (only with a permissively licensed decoder) and EXIF orientation; multi-page TIFF/PDF, very large files, original EXIF date as a date hint

### m30-ocr-dates — printed date/place text on borders · status: planned (only if time is left; permissive OCR model only)

### m15-orientation-v2 — orientation model v2 on DINOv2 · status: planned (last in the night run; check the training set exists first)
- [ ] t01 compare DINOv2 ViT-S/14 and ViT-B/14 (registers, Apache-2.0) on the orientation held-out set (clean + old-print look) and Pi-relevant timings; pick one or ship S with B optional
- [ ] t02 frozen backbone + small head trained on the CC BY 2.0 set, four-turn averaging; target ≥ 95 % clean / ≥ 90 % degraded; orientation-v1 stays as the fallback


## Fixes
<!-- bugs and small changes that are not worth a milestone; each ships as a fix -->

## Later
- Desktop app (user 2026-12-15, maybe): plug-and-play installers for Windows, Linux and macOS built with Tauri (system webview, not Electron; small and light on RAM), reusing the Next.js UI with the Python API packaged as a sidecar (PyInstaller). Optional parts that download today (InsightFace weights, place packs, map regions, Epson files) may keep downloading in this version; the goal is install-and-run. Open points: USB scanning outside Linux needs WIA/TWAIN (Windows) and ImageCaptureCore (macOS), so a first version may ship eSCL Wi-Fi scanning and import only; exiftool stays a separate file next to the app (GPL, subprocess only); code signing (Apple developer account and notarization, a Windows certificate). The Docker image stays the server and Raspberry Pi install. Revisits the container-only decision.
- Release: the arm64 image is built and smoke-tested under qemu here, not on a Pi; run `scripts/smoke.py` on real Pi hardware once.
- Measure split/orient/render timings and memory on a Raspberry Pi 5 (NFR-3); x86 reference: 2.6 s, 490 MB peak for a 300 dpi page with 2 prints.
- Faces: buffalo_s uses buffalo_l's 0.35 match cut-off; tune it on real photos (needs the user's photos).
- Export: verification against real SMB, FTPS (vsftpd/ProFTPD) and Immich servers.
- Multi-user support.
- Google Photos export (append-only scope; OAuth verification hassle for self-hosters).
- iCloud export (experimental, unofficial pyicloud upload).
- Other scanner brands: test matrix and brand notes.

## Debate
