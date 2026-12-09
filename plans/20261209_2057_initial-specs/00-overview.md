# 00 — Overview

## Purpose

ImmaScan is a self-hosted web app for digitizing old printed photos. You lay several
prints on a flatbed scanner, scan once, and ImmaScan splits the page into separate photos,
straightens and orients them, restores faded colour and removes dust, then lets you add
date, place, description and people. That information is written into the files as
EXIF/XMP, and the finished photos are sent to a photo library or file server.

The name comes from Sumerian *imma*, "record, clay tablet".

## Users

- **v1: one user per install.** It is a self-hoster digitizing a family archive over months
  of sessions, on their own hardware: Linux PC/server, Raspberry Pi 4/5 (64-bit) or a
  Mac with Docker Desktop.
- Multi-user support is a roadmap item.

## What it is and is not

- **Staging area, not an archive.** Photos live in ImmaScan only until they are exported.
  The cleanup policy after export is a user setting. People and face samples are the
  exception: they persist, so recognition keeps working across sessions.
- **Local first.** Every v1 feature works with no internet: processing, face recognition,
  geocoding (downloaded GeoNames packs) and maps (downloaded PMTiles regions). Online
  services (Nominatim, OSM tiles) are optional settings.
- **Container only.** Installation is Docker/Podman only, with multi-arch images
  (linux/amd64, linux/arm64). Native install is a non-goal for now.
- **Scanner-agnostic.** Scanning goes through SANE: sane-airscan for eSCL/WSD network
  scanners, plus any SANE backend reachable from the container. Epson's epsonscan2 is
  an opt-in, user-built image variant (amd64 only). Importing scan files is a first-class
  input that works on every platform.
- **Public repo.** Licence: PolyForm Noncommercial 1.0.0, with a CLA for outside
  contributions. Code, docs and commits are in English; the UI is English with a Turkish
  translation.

## Scope v1

1. Scan via SANE, or import image files (drag and drop, multi-file).
2. Detect, split and crop multiple prints, with a manual corner editor.
3. Deskew and orientation (90/180/270), with one-click fixes.
4. Our own restoration, whatever the source: colour restoration of faded prints, and
   dust/scratch removal (opt-in, mask preview).
5. Before/after compare (split slider plus hold-to-see-original) on every processing step.
6. Duplicate / near-duplicate warning, never auto-delete.
7. Metadata:
   - Dates can be fuzzy (year, season, decade) or empty. An empty date gives a reminder
     and never blocks.
   - Place by typed name (geocoded), from favourites, or picked on a map.
   - Description.
8. Faces:
   - Detect faces; the user names people and assigns a life stage (childhood / youth /
     adulthood) per sample.
   - Stage is suggested from birth year plus photo date.
   - Recognition suggests names for new faces from all samples of every person.
   - Names are written as XMP-MWG face regions plus keywords.
9. Pluggable models:
   - Permissive defaults (YuNet, SFace, MI-GAN) ship inside the core image.
   - Optional models (e.g. InsightFace, research-licence weights) run in separate runner
     containers that download their own weights.
10. Export to local folder, SMB, FTP/SFTP, Immich.
11. Post-export cleanup policy: auto-delete, manual, or after N days.
12. Platform support matrix shown in README and inside the app.

## Non-goals v1

- Back-side scanning and front/back matching (dropped).
- Colourizing black and white photos.
- Multi-user and auth beyond one local password.
- Internet exposure. Access is LAN only; no TLS or reverse proxy shipped.
- Native (non-container) install.
- Google Photos export (later), iCloud export (experimental, later).
- Permanent archive or DAM features (albums, search across years). Immich and others do
  that.

## Anti-goals (failure even if it "works")

- Losing the user's tagging work: names and faces vanish after a model switch or a
  cleanup.
- Destroying the original scan before the user has accepted the result.
- Real family photos leaking into the public repo (fixtures, screenshots).
- Blocking the flow on missing optional data (no date, no place, no faces).
