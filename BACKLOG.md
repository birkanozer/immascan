# Backlog

## Incoming
<!-- The user adds anything here, in any form. Claude empties it at every triage. -->

## Milestones
<!-- Living roadmap (seeded from plans/archive/20261209_2057_initial-specs/10-roadmap.md). Order = priority. -->
<!-- Agreed order (2026-12-14): Fixes + m18 in parallel, then m20 + m19, then m16 + m17 (both shipped), m15 last. One release per milestone. Review-screen fixes (loupe, slider, render status, face-box undo) are done inside m16. -->

<!-- Night run (user 2026-12-17): after the weekly token reset, work this queue top to bottom unattended; each milestone is gated, released to dev and promoted to main on its own. Items that need the user's hardware, data, accounts or a product decision stay in Later. -->

### m23-compare-ab — A/B compare, alternate crossfade, unified Instagram-like Review · status: planned (plans/20261216_2227_m23-compare-ab)
- [ ] t01 colour preview endpoint (CLAHE) · t02 compare sources logic · t03 compare bar + alternate + labels · t04 unified layout + preset strip · t05 dev-server verification

### fix batch — Fixes section + flaky test + look pairing · status: planned
- [ ] the three Fixes entries; `test_photos.py::test_export_carries_the_rotation` flake; look pairing records two looks when the server resolves keep_tone after > 400 ms (v1.15.0 final review)

### m15-orientation-v2 — orientation model v2 on DINOv2 · status: planned (start after the weekly token reset)
- [ ] t01 compare DINOv2 ViT-S/14 and ViT-B/14 (registers, Apache-2.0) on the orientation held-out set (clean + old-print look) and Pi-relevant timings; pick one or ship S with B optional
- [ ] t02 frozen backbone + small head trained on the CC BY 2.0 set, four-turn averaging; target ≥ 95 % clean / ≥ 90 % degraded; orientation-v1 stays as the fallback

### m24-restore-presets — distinct presets and Pi speed · status: planned
- [ ] Strong colour cast and Dark made measurably distinct from Faded on the synthetic + licensed set, or merged/dropped; "same as X" when two presets look alike on a photo; yellowed colour portrait not taken for Sepia; kept-tone clipping and preview edge misses (Later "Restoration presets")
- [ ] store colour parameters / LUT for speed on a Pi; re-tile masters cut before v0.8.0

### m25-export — export completeness · status: planned
- [ ] pre-provisioned target secrets via `*_FILE`; SFTP key authentication; target edit form; hint when the Folder target's `/export` is missing
- [ ] lossless export of the restored photo (TIFF with EXIF/XMP) and metadata on lossless master exports

### m26-ops-polish — jobs, lists, theme, e2e, proxy · status: planned
- [ ] Jobs screen paging and filter; Review beyond the first 200 photos; progress reporting from the remaining job handlers
- [ ] manual dark mode switch; e2e in Turkish and a failed-export path; reverse-proxy example with TLS

### m27-faces-places-scanners — loose ends · status: planned
- [ ] runner re-key race; model runner image trim; nearest place prefers GeoNames class P; scanner repair offers the failing SANE way; mDNS discovery of network scanners
- [ ] duplicates: rotation-invariant hashes, compare view for different aspect ratios; offline map labels

### m28-import-phone — phone shots and other scans · status: planned
- [ ] perspective (keystone) correction, glare handling, HEIC and EXIF orientation; multi-page TIFF/PDF, very large files, original EXIF date as a date hint

### m29-ocr-dates — printed date/place text on borders · status: planned (only if time is left; permissive OCR model only)

## Fixes
<!-- bugs and small changes that are not worth a milestone; each ships as a fix -->
- `test_split.py` 16-bit test now calls `imaging.render` directly and can race the render job, so it no longer covers the 16-bit path over HTTP (v1.13.0 loupe change).
- Photo delete: a queued face job (runner slow or down) blocks delete with 409 `photo_processing` until it runs; consider cancelling the photo's queued jobs on delete instead (v1.13.0 review).
- Cleanup: an exported photo whose master file is gone now leaves its scan and raw file (keep-raw rule for uncut photos); clean those scans when cleanup runs (v1.13.0 review).

## Later
- Scanners: when every way of a scanner fails and it has two SANE ways, Settings offers the repair for the first SANE way, which can be the wrong one (m21 final review R3; rare).
- Places: the nearest-place lookup prefers rows with population > 0, so an unpopulated hamlet loses to a populated place farther away within 25 km; storing the GeoNames feature class would let it prefer class P (m16 review, fixes round).
- Desktop app (user 2026-12-15, maybe): plug-and-play installers for Windows, Linux and macOS built with Tauri (system webview, not Electron; small and light on RAM), reusing the Next.js UI with the Python API packaged as a sidecar (PyInstaller). Optional parts that download today (InsightFace weights, place packs, map regions, Epson files) may keep downloading in this version; the goal is install-and-run. Open points: USB scanning outside Linux needs WIA/TWAIN (Windows) and ImageCaptureCore (macOS), so a first version may ship eSCL Wi-Fi scanning and import only; exiftool stays a separate file next to the app (GPL, subprocess only); code signing (Apple developer account and notarization, a Windows certificate). The Docker image stays the server and Raspberry Pi install. Revisits the container-only decision.
- Restoration presets (m20 leftovers): Strong colour cast renders no better than Faded colour on the synthetic set, and the Dark preset scores worse than Faded; tune or drop them after real scans show it. A yellowed colour portrait can be taken for Sepia (auto leaves it nearly uncorrected, ΔE 20). Kept tones clip at the ends on strongly toned prints and the browser preview can miss by up to ~33 levels on a few edge pixels (shortcut in restore.py).
- Faces: two runner re-keys at the same moment (a face job and a Models page load) can hit a database integrity error; one failed request or job, no data lost, the next batch heals it (m19 known edge).
- Faces: buffalo_s uses buffalo_l's 0.35 match cut-off; tune it on real photos. The model runner image is 476 MB; look for a dependency trim.
- Jobs screen lists the newest 50 jobs only (no paging, no filter); Review lists the first 200 photos of a view.
- Dark mode follows the OS only; add a manual switch if asked. Playwright e2e covers one flow in English; add Turkish and a failed-export path.
- Export: a mounted `/export` is needed for Folder targets (compose files mount `./export` since 1.0.0); show a hint in the UI when the folder is missing.
- Release: the arm64 image is built and smoke-tested under qemu here, not on a Pi; run `scripts/smoke.py` on real Pi hardware once.
- Restore: "keep sepia tone" option; store colour parameters / LUT path for speed on a Pi; re-tile masters cut before v0.8.0 (untiled TIFFs need ~3x memory to render rotated).
- Duplicates: rotation-invariant hashes; compare view for photos with different aspect ratios.
- Lossless master exports (`include_master`) carry no metadata yet (TIFF tagging via exiftool). Add a lossless export of the restored photo (TIFF with EXIF/XMP) next to the JPEG, for users who edit further elsewhere.
- Offline map labels (PMTiles extracts have no label layer/fonts yet); reverse geocoding of a map pin.
- Measure split/orient/render timings and memory on a Raspberry Pi 5 (NFR-3); x86 reference: 2.6 s, 490 MB peak for a 300 dpi page with 2 prints.
- Export: pre-provisioned target secrets via `*_FILE` env; SFTP key authentication; target edit form; verification against real SMB, FTPS (vsftpd/ProFTPD) and Immich servers.
- Read printed date/place text on photo borders (OCR) to pre-fill metadata.
- mDNS discovery of network scanners (host network on Linux); manual URL only for now.
- Progress reporting from job handlers (the dispatcher only sets progress 0 to 1 on completion).
- Multi-user support.
- Google Photos export (append-only scope; OAuth verification hassle for self-hosters).
- iCloud export (experimental, unofficial pyicloud upload).
- Other scanner brands: test matrix and brand notes.
- Reverse-proxy / internet exposure example with TLS (then revisit unauthenticated first-run setup).
- Import photos scanned elsewhere or photographed with a phone and run them through the same workflow (split/crop, deskew, orientation, restoration, metadata, faces, export). Phone shots need perspective (keystone) correction of the print's four corners, glare/reflection handling and EXIF-orientation/HEIC input; flat scans from other scanners already import as files today - check what is missing (multi-page TIFF/PDF, very large files, keeping original EXIF dates as a date hint).
- Review compare control: the user picks between the mock-ups (hold to preview / full-image preset switcher / both as one control; snapshot A/B as the fallback) — https://claude.ai/artifact/43WcJp4yJccV31draKAK9k (private) — then build it.
- Show what changed: local contrast (CLAHE) alone is not detected (browser preview has no CLAHE); a failed image load shows no message.

## Debate
- Settings: every setting shows its explanation in a tooltip next to it (user 2026-12-16); conflicts with the m17 ruling 'hint line under the label, no tooltips' — decide at triage.
