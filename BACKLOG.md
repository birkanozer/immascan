# Backlog

## Incoming
<!-- The user adds anything here, in any form. Claude empties it at every triage. -->

## Milestones
<!-- Living roadmap (seeded from plans/archive/20261209_2057_initial-specs/10-roadmap.md). Order = priority. -->
<!-- Agreed order (2026-12-14): Fixes + m18 in parallel, then m20 + m19, then m16 + m17 (m16/m17 start with a mockup discussion once the others ship), m15 last. One release per milestone. Review-screen fixes (loupe, slider, render status, face-box undo) are done inside m16. -->

### m18-scanner-drivers — broader, more automatic driver setup · status: planned
User review: the driver page rejected `epsonscan2-bundle-6.7.80.0.x86_64.deb.tar.gz` ("not an official file ImmaScan recognises"); it should handle more brands and models and be more automatic. Facts: .tar.gz is accepted, but the allowlist holds only 6.7.94 (bundle + source); 6.7.80 is a genuine Epson bundle (sha256 e403d833…0f01, 28,756,076 bytes) that lacks the L3350. On Windows the downloaded .deb.tar.gz opens as a folder (built-in archive view), so users try to upload a folder.
- [ ] t01 clearer rejection (user: the reason must be reported clearly, and download links must point to the newest version): tell apart "Epson file, version not supported (and why, e.g. lacks your model)", "unknown file", "folder"; link the right download (Epson: https://download-center.epson.com/search/, the user's choice of entry point); say on Windows to drag the downloaded file itself, not the opened folder
- [ ] t02 accept the inner packages too (core and plugin .deb from inside the bundle, by allowlisted hash), and several known versions per arch; a script that adds a new Epson release to the allowlist (hash, size, supported model ids read from the package) so updates are a quick reviewed change
- [ ] t03 per-model support info: which scanner (USB id / model) each driver version supports, shown before upload; detect the connected scanner and say which file to get
- [ ] t05 no `docker compose up` after an upload: the `drivers` service becomes a long-running watcher (same isolation: no network, uploads read-only, writes only the `drivers` volume) that prepares a new allowlisted upload right away; the app sees it at the next scan (scanimage re-reads its backends per run). Survives container recreation: the prepared driver lives in the volume and is only re-checked by hash.
- [ ] t04 other brands (HP hplip, Canon, Brother brscan): driver page structure that takes a brand plugin, each brand linking to its own official driver site (user decision); research which are redistributable or user-upload only; real support and tests later with help from users who own those scanners
- Rulings (main loop, pending user confirmation): official versions that lack the connected model are accepted with a "does not support your <model>" warning (useful for other models); the Epson link goes to the search page and names the newest version ImmaScan knows (Epson blocks automated lookups); a new Epson release becomes a small ImmaScan update via the allowlist script


### m20-restore-presets — more restoration presets · status: planned
User review: colour restoration has one preset (its Advanced details are good); other photo types need their own. Today there is one colour algorithm (fade correction: levels, neutral balance, gamma, LAB lightness, optional CLAHE) which leaves sepia and black-and-white prints alone, plus dust repair (MI-GAN) as a separate step.
- [ ] t00 real test material first (user: work from real scans, not only synthetic ones): collect raw, uncorrected scans of old prints from openly licensed archives (public domain / CC: e.g. Library of Congress, Wikimedia Commons, Flickr Commons) covering faded colour, B&W, sepia, colour cast, dark; keep the images out of git (no real faces in the repo), commit only a manifest (URL, licence, type) and the measured results; contact sheets for the user to judge by eye
- [ ] t01 presets (user decisions: with auto correction off nothing is suggested; with it on the app suggests a preset automatically (ruling pending confirmation: and applies it), and how it picks is documented clearly in the README; "keep tone" is an option on every preset, not only sepia): Faded colour (today's), Black and white (neutral grey, contrast/levels, remove colour cast), Sepia (keep the tone, restore contrast) and Sepia to neutral (remove the tone), Strong colour cast (heavy yellow/magenta shift), Dark/underexposed
- [ ] t02 presets feed the same Advanced controls (preset = starting values), work with the instant preview LUT and render cache; per-album/global default preset
- [ ] t03 test set with synthetic aged prints per type, measured before/after


### m19-face-model-setup — one-step InsightFace setup · status: planned
User review: how to download and activate InsightFace is not clear; it should be more automatic.
- [ ] t01 the model runner service ships in the compose file and runs by default (user choice: idle and light until weights are downloaded; one line turns it off), small, no weights so nothing has to be copied from the README; Settings › Models shows it, with the InsightFace licence text and an "Accept and download" button; the runner downloads the weights itself after acceptance; the runner address is filled in automatically
- [ ] t02 status and progress in the UI (downloading, ready, error), remove/redownload, works on amd64 and arm64; default pack buffalo_l on amd64, buffalo_s on arm64, changeable in Settings (user agreed); README updated


### m16-editor-layout — Instagram-style photo editor layout · status: planned
User request: on mobile the photo settings sit far below the photo; an Instagram-like editor would be better, and the desktop version could work the same way.
- [ ] t01 mockups first (mobile and desktop, EN/TR) for the user to pick from: photo stays in view at the top (sticky), a horizontal strip of tool tabs under it (Crop/Rotate, Colour, Dust, Details: date/place/album, Faces), the active tool's controls (sliders, toggles) in a short panel below; before/after and zoom/loupe work by touch on the photo
- [ ] t02 Review screen rebuilt on the chosen layout (mobile first; desktop the same model or a side-panel variant, decided at t01), keyboard and screen-reader access kept
- [ ] t03 visual pass at 390 px and 1440 px, axe clean, light and dark
- [ ] t04 place picking in Review redesigned (user did not like it): offline search and map pick in one integrated control (search results and the map in the same panel, pick from either), consistent button spacing; no separate "Save" step that is easy to miss: a place picked from search or the map is applied (autosave, with undo) or the pending change is made obvious


### m17-settings-redesign — fewer, clearer Settings pages · status: planned
User review: Scanner drivers and Platform support could be one page; Places and Maps could be one page; help texts sit too far from their fields.
- [ ] t01 mockups for the merged pages before building: "Scanners & platform" (drivers + platform support) and "Places & maps" (GeoNames packs + offline map regions + Nominatim)
- [ ] t02 map downloads: a progress bar with a Cancel button right under the download form; several downloads can be queued back to back, each with its own progress and cancel (jobs already exist; needs cancellation and per-job progress)
- [ ] t03 help texts next to their field (inline hint under the label or an accessible tooltip/info button), e.g. "Detail level (zoom)"; one pattern used on every settings form
- [ ] t04 build the merged pages, visual pass EN/TR at 390 and 1440 px, axe clean





### m15-orientation-v2 — orientation model v2 on DINOv2 · status: planned (start after the weekly token reset)
- [ ] t01 compare DINOv2 ViT-S/14 and ViT-B/14 (registers, Apache-2.0) on the orientation held-out set (clean + old-print look) and Pi-relevant timings; pick one or ship S with B optional
- [ ] t02 frozen backbone + small head trained on the CC BY 2.0 set, four-turn averaging; target ≥ 95 % clean / ≥ 90 % degraded; orientation-v1 stays as the fallback

## Fixes
<!-- bugs and small changes that are not worth a milestone; each ships as a fix -->
- [ ] (in m16) Loupe (desktop too): when the loupe is on it must magnify right where the mouse/finger is (a lens that follows the pointer over the photo), not open a separate view somewhere else on the page.
- [ ] (in m16) Review: drop the "Rendered photo is updating…" status line; it flashes for a split second when a cached step (e.g. Dust) is toggled and shifts the layout. Show render progress without moving anything (e.g. a small spinner overlaid on the photo, only if the render takes longer than ~300 ms).
- [ ] Layout: Review and Gallery page side margins differ from the other pages; use the same page container.
- [ ] Maps: picking a country now fills the name, but the country dropdown keeps showing "–" instead of the chosen country.
- [ ] Places: the GeoNames pack dropdown is not in alphabetical order of the shown (localised) names; sort with the UI locale's collation (Intl.Collator, Turkish rules for TR).
- [ ] Mobile: pages scroll sideways and content is cut off on the left (seen on Albums, iPhone/Brave): the top nav (Review, Gallery, Albums, People, Export, Jobs…) is wider than the screen and pushes the layout; nav should scroll or collapse inside its own row, page width must never exceed the viewport (check every screen at 390 px).
- [ ] (in m16) Mobile: the before/after slider jumps to wherever the finger touches instead of following a drag of its handle (touch drag should move from the current position).
- [ ] (in m16) Mobile: the loupe jumps to the touched point and does not follow the finger while it moves.
- [ ] (in m16) Faces: undo for a face box moved or resized by mistake (at least one step back; keyboard and a visible button).
- [ ] faces: a box the user deleted comes back on the next detection (rotation, re-detect, person deletion) because rejected boxes are not remembered; store them or compare against deleted boxes

## Later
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
