# Backlog

## Incoming
<!-- The user adds anything here, in any form. Claude empties it at every triage. -->

## Milestones
<!-- Living roadmap (seeded from plans/archive/20261209_2057_initial-specs/10-roadmap.md). Order = priority. -->
### m09-orientation-model — orientation classifier trained on CC-BY data (replaces the face vote as primary signal) · status: planned
- [ ] t01 dataset (CC-BY images, licence list), training script, small ONNX model
- [ ] t02 integrate with the face vote; accuracy report
### m10-near-duplicates — embedding-based near-duplicate detection (DINOv2 / SigLIP2) · status: planned
- [ ] t01 embedding model (licence check), cosine search, thresholds on real rescans
### m11-worker-container — separate worker container for faces and image processing · status: planned
- [ ] t01 worker entrypoint + compose service; API keeps the queue; Pi memory notes

### m12-epson-drivers — Epson Scan 2 driver onboarding for lossless scans (USB, and Wi-Fi on amd64) · status: planned (after the 6.7.94 probe)
- [ ] t01 onboarding page: links to Epson's download page per platform, drag-and-drop upload, licence notice (plugin EULA), files kept in /data/drivers/
- [ ] t02 official-files allowlist: sha256 of known Epson bundles/sources (6.7.94.0 bundle + source to start); unknown files refused
- [ ] t03 driver-preparation container (one-shot, before the app): prefers the prebuilt debs (amd64), builds from source on arm64; no root, no network, no package scripts; output in /data/drivers/epsonscan2; reruns only when a file hash changes
- [ ] t04 app integration: "epsonscan2" scanner kind (USB + network IP), lossless TIFF scans into the existing pipeline; platform page and docs
### m13-review-workflow — scanners in Settings, auto split, zoom and loupe, render versions · status: planned
- [ ] t01 scanners managed in Settings: user-given names, several scanners, per-scanner presets (dpi, mode, auto colour); the Scan page only picks one
- [ ] t02 after a scan, go to Split automatically (setting, default on)
- [ ] t03 Review: zoom (wheel, pinch, pan) and a loupe reading the full-resolution image
- [ ] t04 render versions: server cache keyed by a hash of source + settings, so toggling a step back is instant; kept N days after save (Settings, default 5), removed with the photo by cleanup
- [ ] t05 instant preview: the API sends the global colour steps (levels, balance, gamma, lightness) as curves/LUT, the browser applies them to the preview; local steps (CLAHE, dust, deskew) stay server-side and use the cache
### m14-albums-gallery — albums with presets, gallery, face auto-tagging · status: planned
- [ ] t01 albums: optional album before scanning; a built-in Default album always uses the global settings; other albums can override presets (scanner, dpi, auto colour, auto split)
- [ ] t02 album bulk date and place: fill empty photo fields; photo-level values win; moving swaps values that came from the old album's defaults
- [ ] t03 move unfinished photos (one or many) between albums; finished photos stay; processing is not re-run
- [ ] t04 gallery page: finished photos only, saved version only, large view, "back to edit" under each
- [ ] t05 face auto-tagging above a confidence bar (default: the current "likely" bar, adjustable in Settings); shown as auto, one click to confirm or change; unconfirmed auto tags are not recognition samples
- [ ] t06 desktop visual pass (1440x900, EN and TR, every screen) if not shipped earlier as v1.0.1

## Fixes
<!-- bugs and small changes that are not worth a milestone; each ships as a fix -->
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

## Debate
