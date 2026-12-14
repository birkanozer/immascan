# Backlog

## Incoming
<!-- The user adds anything here, in any form. Claude empties it at every triage. -->

## Milestones
<!-- Living roadmap (seeded from plans/archive/20261209_2057_initial-specs/10-roadmap.md). Order = priority. -->
<!-- Agreed order (2026-12-14): Fixes + m18 in parallel, then m20 + m19, then m16 + m17 (m16/m17 start with a mockup discussion once the others ship), m15 last. One release per milestone. Review-screen fixes (loupe, slider, render status, face-box undo) are done inside m16. -->

### m17-settings-redesign — fewer, clearer Settings pages · status: planned
User review: Scanner drivers and Platform support could be one page; Places and Maps could be one page; help texts sit too far from their fields.
- [ ] t01 mockups for the merged pages before building: "Scanners & platform" (drivers + platform support) and "Places & maps" (GeoNames packs + offline map regions + Nominatim)
- [ ] t02 map downloads: a progress bar with a Cancel button right under the download form; several downloads can be queued back to back, each with its own progress and cancel (jobs already exist; needs cancellation and per-job progress)
- [ ] t03 help texts next to their field (inline hint under the label or an accessible tooltip/info button), e.g. "Detail level (zoom)"; one pattern used on every settings form
- [ ] t04 build the merged pages, visual pass EN/TR at 390 and 1440 px, axe clean





### m21-scanner-records — one record per physical scanner · status: planned
Source: user request 2026-12-14 (triaged from Incoming).
- [ ] t01 group every entry found for the same device (USB via Epson Scan 2, USB via an open-source SANE backend, Wi-Fi/eSCL) under one scanner in Settings; today each entry is a separate scanner and a scan uses exactly the one the user added
- [ ] t02 scans prefer the vendor driver over an open-source backend, and USB over Wi-Fi; the other paths are fallbacks (user decision 2026-12-14); migration of existing scanner rows keeps presets


### m15-orientation-v2 — orientation model v2 on DINOv2 · status: planned (start after the weekly token reset)
- [ ] t01 compare DINOv2 ViT-S/14 and ViT-B/14 (registers, Apache-2.0) on the orientation held-out set (clean + old-print look) and Pi-relevant timings; pick one or ship S with B optional
- [ ] t02 frozen backbone + small head trained on the CC BY 2.0 set, four-turn averaging; target ≥ 95 % clean / ≥ 90 % degraded; orientation-v1 stays as the fallback

## Fixes
<!-- bugs and small changes that are not worth a milestone; each ships as a fix -->
- [ ] Whole-branch Opus review of m16 (shipped as v1.10.0 without it: the agy Claude quota ran out and the user chose to review once all milestones are done). Review the v1.9.0..v1.10.0 range together with the later milestones' final reviews; m16 per-task reviews (Sonnet, Gemini) and a Gemini Neon whole-branch review did run.
- [ ] Places packs: when a pack import fails, its new `geo_names` rows are removed by rowid (`rowid > last_old`), but FTS5 can reuse rowids after a pack delete, so the cleanup can miss or remove the wrong rows. Remove them by pack (as `geo_coords` does since m16) instead. Found in the m16 review; older than m16.
- [ ] Scan: when the device sends no image (Epson Scan 2 says "Document feeder out of documents" for any empty first page, seen on an L3350 with no paper/ink while on the flatbed), answer a `scanner_not_ready` code with "check the scanner's panel" instead of the generic `scan_failed`.

## Later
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

## Debate
