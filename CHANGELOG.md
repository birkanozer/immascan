# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [v0.8.0] - 2026-12-10

### Added

- Restore (m03): every photo is rendered from its master and stored settings in a job (`render.jpg`, re-made whenever rotation, colour or dust settings change or the photo is re-cut); until then the image is built on request, so exports and previews always match the settings. The Review compare shows the master against the processed photo.
- Colour restoration with a strength slider and an optional local-contrast (CLAHE on L) switch, on by default only for prints that look faded (channel end points drifted apart with no true black left, or a yellowed paper border); unfaded, toned (sepia, B&W), low-key and high-key prints keep their look unless the user turns it on: per-channel percentile stretch, a paper border made neutral white, per-channel gamma for a strong midtone cast, LAB levels. Statistics come from a ~1 Mpx copy without the paper border and caption. Turned on for an unfaded print the change is mostly contrast (mean ΔE ≈ 5 on the reference prints); toned (sepia) prints come out neutral grey.
- Dust and scratch removal, opt-in per photo: a detection job draws a mask of isolated grey specks and hairs (texture, edges, coloured detail and the paper border/caption left out), Review shows it over the photo for brushing and approval, and only an approved mask is filled: Telea for specks and hairs, MI-GAN (MIT, sha256-pinned ONNX fetched at image build, not kept in git; `scripts/dev_models.sh` for development, Telea when it is absent) for thicker defects. Nothing outside the mask changes. The mask brush works with mouse, touch or keyboard (arrows, Space, + and −). API: `PATCH /api/photos/{id}` `colour`/`dust`, `GET`/`PUT /api/photos/{id}/dustmask`.
- Ready: `PATCH /api/photos/{id}` and the batch PATCH take `status: review | ready` (never out of exported, only for a cut photo, never blocked by a missing date, place or names); Review has a "Ready ✓" button (Ctrl+Enter) and a To review / Ready switch, so photos can go to Export from the UI.
- The dust mask editor has its own before/after slider and hold `\` to see the original.
- Duplicate warning: pHash + dHash of the oriented render against photos still in ImmaScan and the hashes of exported ones; "duplicate" (pHash ≤ 6 with dHash ≤ 10) or "possible duplicate" (≤ 12) chip in Review, with compare for a photo still here. Never deletes.

### Changed

- Master crops are tiled TIFFs: rendering a rotated 35 Mpx photo needs about 0.4 GB instead of 1.2 GB.
- New dependency: onnxruntime (MIT).
- Exports hash the file they send when a photo has no hash yet, so a photo exported before its render finished is still caught as a duplicate later.
- At start, only photos in review or ready without a render get one queued (not exported ones, not ones whose last render failed).

## [v0.7.0] - 2026-12-10

### Added

- Faces (m05): YuNet finds faces on the oriented photo in a job after every cut, rotation fix and re-detect request; each face gets a 112 px aligned crop (kept under `faces/`) and an SFace embedding (Apache-2.0, sha256-pinned, ships in the image) stored with its model id. Boxes can be added, moved and deleted by pointer or keyboard; they follow rotation.
- People: name, note and birth year; assign, confirm and clear names; life stage suggested from birth year and photo year (thresholds in the `stage_thresholds` setting, default 13 and 26); suggestions rank people by their best sample (cosine, per-model threshold, "likely" and "maybe"). People screen with samples by stage, move and delete.
- Erasure: deleting a person or a sample removes crops and embeddings; Settings has "Delete all face data" (people stay). Removing a photo or its box drops samples nobody named.
- Models: model-runner image serves one registry entry (`IMMASCAN_MODEL`), downloads its weights only after `IMMASCAN_ACCEPT_LICENCE=true`, checks sha256, never ships them; first entry is InsightFace buffalo_l (non-commercial licence shown in `/info` and Settings). Settings > Models lists built-ins and runners with health and licence, registers runner URLs (LAN only), switches the active embedder and re-embeds every stored crop; old vectors stay.
- Settings > General: editable life-stage ages (`GET`/`PUT /api/settings/stage_thresholds`). A new name recomputes the stage; clearing it resets it.
- Export carries named faces: MWG-RS regions on the oriented image, `PersonInImage`, `People|name` / `People/name` keywords (m04's writer); the export option `strip_faces` (checkbox on the Export screen) leaves all of it out. Stage suggestions use the photo's date from m04.
- API: `/api/photos/{id}/faces`, `/api/faces/{id}`, `/api/faces/{id}/suggestions`, `/api/people`, `/api/samples`, `/api/faces-data`, `/api/models`, `/api/settings/embedder`.

### Changed

- SQLite runs with `secure_delete`, so erased face vectors are overwritten on disk. Cleanup removes a photo's unnamed face samples with it (named ones stay). Re-detection after a re-crop hands a named sample its new box. SFace's and YuNet's licence texts ship next to the weights. Runner ids must match `[a-z0-9][a-z0-9_.-]{0,63}`.
- SFace is not in the repo: the image build fetches it (sha256-checked) and `scripts/dev_models.sh` puts it in `~/.cache/immascan/models` for development; face tests skip without it.

### Fixed

- The outbound address guard also judges IPv4 hidden in IPv6 (mapped, 6to4, Teredo) and refuses CGNAT 100.64.0.0/10 and NAT64 prefixes.
- PMTiles directories with more than one gzip member are refused (the extra member would have been inflated without the size cap).

## [v0.6.1] - 2026-12-10

### Fixed

- Outbound requests to configured URLs (map tile source, Nominatim, GeoNames download) are guarded like scanners: http(s) only, the host is resolved once per request and the connection goes to that checked address, loopback, link-local (cloud metadata), unspecified, multicast and reserved addresses are refused (LAN servers stay allowed), redirects are refused (GeoNames: followed but every hop checked), and a bad URL is rejected when saved (`422`).
- Remote PMTiles archives can no longer exhaust memory: root, leaf directory and metadata lengths are capped at 16 MiB, a tile at 8 MiB, response bodies are read against the requested length and decompressed directories and metadata are capped at 64 MiB (`archive_too_large`).

## [v0.6.0] - 2026-12-10

### Added

- Metadata (m04): fuzzy dates (exact, month, year, season, decade, range, circa; EN and TR input with a live preview), place (typed offline search over GeoNames packs, favourites, optional Nominatim on an explicit search, map picker), description; single and batch edit (`PATCH /api/photos/{id}`, `PATCH /api/photos`); the empty-date reminder flag `date_missing` in every photo payload. Review screen has the metadata panel and a batch selection.
- Settings: Places (GeoNames country and city packs, favourites, Nominatim URL) and Maps (online tiles on or off, offline regions extracted from a PMTiles archive by bbox and zoom, served with range requests).
- Exports are tagged with exiftool: `DateTimeOriginal` for exact dates, partial XMP dates for month and year, a keyword for seasons, decades, ranges and circa dates, GPS and place names, description (EXIF, XMP, IPTC), keywords (`ImmaScan`, people) in IPTC, XMP and the digiKam and Lightroom hierarchies, face regions and `CreatorTool`. A tagging failure fails that export (`metadata_failed`).

### Changed

- `PATCH /api/photos/{id}` takes rotation and the metadata fields in one request; unknown fields are rejected.
- Export tests need exiftool on the PATH (the image has it).

## [v0.5.0] - 2026-12-10

### Added

- Split and crop (m02): every saved scan or import is split into photos in a job after its preview. Classical detector on the preview (lid colour from the page margin, colour mask closed by edges so white-bordered prints on a white lid and lid-coloured sky still count), touching prints separated along straight gutters on a ~200 dpi copy of their region; deskew from a refined rectangle; master crops cut once from full resolution with pyvips (TIFF at the source's bit depth, EXIF orientation ignored).
- Orientation: YuNet face detector (MIT, sha256-pinned, ships in the image) votes over the 4 rotations; no faces or no clear winner marks the photo "orientation unsure". Rotation is stored, never applied to the master.
- API: `POST /api/scans/{id}/detect`, `GET`/`PUT /api/scans/{id}/rects` (re-crop job; edited boxes keep their photo rows, unchanged ones are not cut again, re-detect keeps photos it still matches), `GET /api/photos`, `GET`/`PATCH /api/photos/{id}` (rotation), `GET /api/photos/{id}/image?variant=preview|original|render`.
- Split screen (draggable, resizable, rotatable boxes, add, delete, re-detect, accept; keyboard operable) and Review screen (before/after compare with split slider and hold `\`, previous/next, rotate buttons, orientation-unsure chip), EN and TR.

### Changed

- Exports carry the photo's rotation: `export_file` encodes the shared `imaging.render` (master + rotation, 8-bit sRGB) until a render file exists.
- One image-open helper for scans, imports and crops: magic bytes first, only the JPEG, PNG and TIFF loaders unblocked in libvips, operation cache off so re-cut files are never served stale.

## [v0.4.0] - 2026-12-10

### Added

- Export (m06): targets for a local folder (confined to `IMMASCAN_EXPORT_ROOT`), SMB, FTP/FTPS, SFTP and Immich; credentials are encrypted at rest with `secret.key` and write-only in the API; SFTP host keys are pinned on first use and shown in the UI; changing a target's server needs the secret again.
- Export jobs with per-photo status, retry, filename template (date, place, sequence), optional lossless master; Export screen with targets, photo choice, options and progress; Immich face-import hint.
- Cleanup after export: policies `auto`, `manual`, `after_days` (daily pass) and "Clear exported" with confirmation; people, face samples, embeddings, export hashes and places are kept.

### Changed

- Settings page lists the Platform page and the cleanup policy.

## [v0.3.0] - 2026-12-10

### Added

- Full data model (migration 0002): scanners, scans, photos, places, people, face samples and embeddings, photo faces, export targets, exports, export hashes, GeoNames (FTS5), tile regions, models.
- Scanning: a direct eSCL client for network scanners (HTTPS, best JPEG quality the device offers, full platen, jobs always finished, LAN-only addresses pinned against DNS rebinding, hardened XML and size limits) and SANE (`scanimage`) for USB and other devices; scanner registry API with a per-device self-signed certificate opt-in; scan jobs that store the bytes as received.
- File import (JPEG, PNG, TIFF): magic-byte check, size and 200 Mpx limits, untrusted libvips loaders blocked; previews built in the worker.
- Scan page (scanner picker, add by URL, resolution and mode, progress, drop zone, recent scans) and Settings → Platform support, with the support matrix in the README.
- Probe report for the Epson L3350 (Wi-Fi eSCL up to 1200 dpi, JPEG only; USB not supported by free SANE backends or epsonscan2 6.7.80).

### Changed

- The image uses the pyvips binary wheel (LGPL libvips) instead of Debian's libvips package.

## [v0.2.2] - 2026-12-10

### Added

- `scripts/leak_scan.py` leak guard in the gate: secrets, e-mail addresses, home paths, LAN addresses and the personal lists (`~/.claude/leak-strings.txt`, git-ignored `.leak-scan-personal.txt`) over the working tree, or with `--range A..B` over the lines a push adds.
- Brand kit wired into the app: favicon, Apple touch icon and PWA manifest, the lockup in the header, brand indigo as the PrimeReact primary colour; logo and tagline in the README.

## [v0.2.1] - 2026-12-10

### Added

- Brand kit in `docs/brand/`: brand guide (EN/TR), ready-made copy, an AI brief with prompt templates, `brand.json`, the logo (icon, glyphs, wordmarks, lockups, PNG sizes, favicon), social cards, palette and colour tokens; `scripts/brand_assets.py` regenerates the images.

## [v0.2.0] - 2026-12-10

### Added

- Release workflow: a `v*` tag builds both images natively on amd64 and arm64 and publishes them to GHCR (`vX.Y.Z`, `X.Y`, `dev`); promoting a release to `main` also tags it `latest`.
- Deploy kit in `deploy/`: a compose file for the published image (also shipped inside the core image at `/app/deploy/compose.yaml`), `immascan-update.sh` that updates image and compose file together, systemd user timer units for a daily update, and an install guide.

### Changed

- The repository is public; release images are public on GHCR (`ghcr.io/birkanozer/immascan`, `ghcr.io/birkanozer/immascan-model`).

## [v0.1.0] - 2026-12-10

### Added

- uv workspace with the FastAPI API skeleton (health, problem+json errors, settings from `IMMASCAN_*`), the model-runner skeleton and a fixture guard.
- SQLite (WAL) with Alembic migrations on startup and a process-pool job dispatcher.
- Password setup and login with a signed session cookie (revoked on logout via a session generation bound to the password hash), CSRF header, login rate limit and `GET /api/session`; every other `/api/*` route requires a session.
- Jobs API: `GET /api/jobs` (cursor pagination), `GET /api/jobs/{id}`, `POST /api/jobs/{id}/retry`.
- Next.js static-export web shell with English and Turkish UI, setup and login pages, and navigation placeholders; the API serves it at `/`.
- Multi-arch (amd64, arm64) container images for the core and the model runner, a bake file and a hardened `compose.yaml` example; `IMMASCAN_TRUSTED_PROXIES` for the Secure session cookie behind a proxy.
- Per-component `CLAUDE.md`, README quick start, `CONTRIBUTING.md` with the contributor licence agreement.
