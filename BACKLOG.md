# Backlog

## Incoming
<!-- The user adds anything here, in any form. Claude empties it at every triage. -->

## Milestones
<!-- Living roadmap (seeded from plans/archive/20261209_2057_initial-specs/10-roadmap.md). Order = priority. -->




### m16-editor-layout — Instagram-style photo editor layout · status: planned
User request: on mobile the photo settings sit far below the photo; an Instagram-like editor would be better, and the desktop version could work the same way.
- [ ] t01 mockups first (mobile and desktop, EN/TR) for the user to pick from: photo stays in view at the top (sticky), a horizontal strip of tool tabs under it (Crop/Rotate, Colour, Dust, Details: date/place/album, Faces), the active tool's controls (sliders, toggles) in a short panel below; before/after and zoom/loupe work by touch on the photo
- [ ] t02 Review screen rebuilt on the chosen layout (mobile first; desktop the same model or a side-panel variant, decided at t01), keyboard and screen-reader access kept
- [ ] t03 visual pass at 390 px and 1440 px, axe clean, light and dark

### m15-orientation-v2 — orientation model v2 on DINOv2 · status: planned (start after the weekly token reset)
- [ ] t01 compare DINOv2 ViT-S/14 and ViT-B/14 (registers, Apache-2.0) on the orientation held-out set (clean + old-print look) and Pi-relevant timings; pick one or ship S with B optional
- [ ] t02 frozen backbone + small head trained on the CC BY 2.0 set, four-turn averaging; target ≥ 95 % clean / ≥ 90 % degraded; orientation-v1 stays as the fallback

## Fixes
<!-- bugs and small changes that are not worth a milestone; each ships as a fix -->
- [ ] Mobile: pages scroll sideways and content is cut off on the left (seen on Albums, iPhone/Brave): the top nav (Review, Gallery, Albums, People, Export, Jobs…) is wider than the screen and pushes the layout; nav should scroll or collapse inside its own row, page width must never exceed the viewport (check every screen at 390 px).
- [ ] Mobile: the before/after slider jumps to wherever the finger touches instead of following a drag of its handle (touch drag should move from the current position).
- [ ] Mobile: the loupe jumps to the touched point and does not follow the finger while it moves.
- [ ] Faces: undo for a face box moved or resized by mistake (at least one step back; keyboard and a visible button).
- [ ] faces: a box the user deleted comes back on the next detection (rotation, re-detect, person deletion) because rejected boxes are not remembered; store them or compare against deleted boxes

## Later
- Jobs screen lists the newest 50 jobs only (no paging, no filter); Review lists the first 200 photos of a view.
- Dark mode follows the OS only; add a manual switch if asked. Playwright e2e covers one flow in English; add Turkish and a failed-export path.
- Export: a mounted `/export` is needed for Folder targets (compose files mount `./export` since 1.0.0); show a hint in the UI when the folder is missing.
- Release: the arm64 image is built and smoke-tested under qemu here, not on a Pi; run `scripts/smoke.py` on real Pi hardware once.
- Restore: "keep sepia tone" option; store colour parameters / LUT path for speed on a Pi; re-tile masters cut before v0.8.0 (untiled TIFFs need ~3x memory to render rotated).
- Duplicates: rotation-invariant hashes; compare view for photos with different aspect ratios.
- Lossless master exports (`include_master`) carry no metadata yet (TIFF tagging via exiftool).
- Offline map labels (PMTiles extracts have no label layer/fonts yet); reverse geocoding of a map pin.
- Measure split/orient/render timings and memory on a Raspberry Pi 5 (NFR-3); x86 reference: 2.6 s, 490 MB peak for a 300 dpi page with 2 prints.
- Export: pre-provisioned target secrets via `*_FILE` env; SFTP key authentication; target edit form; verification against real SMB, FTPS (vsftpd/ProFTPD) and Immich servers.
- Read printed date/place text on photo borders (OCR) to pre-fill metadata.
- mDNS discovery of network scanners (host network on Linux); manual URL only for now.
- USB scanning for the Epson L3350: retest with epsonscan2 6.7.93+ (6.7.80 lacks the device).
- Progress reporting from job handlers (the dispatcher only sets progress 0 to 1 on completion).
- Multi-user support.
- Google Photos export (append-only scope; OAuth verification hassle for self-hosters).
- iCloud export (experimental, unofficial pyicloud upload).
- Other scanner brands: test matrix and brand notes.
- Reverse-proxy / internet exposure example with TLS (then revisit unauthenticated first-run setup).
- Import photos scanned elsewhere or photographed with a phone and run them through the same workflow (split/crop, deskew, orientation, restoration, metadata, faces, export). Phone shots need perspective (keystone) correction of the print's four corners, glare/reflection handling and EXIF-orientation/HEIC input; flat scans from other scanners already import as files today - check what is missing (multi-page TIFF/PDF, very large files, keeping original EXIF dates as a date hint).

## Debate
