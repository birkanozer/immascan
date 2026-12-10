# m01-scan-probe — plan

Outcome: a page can be scanned from a real scanner (L3350 over Wi-Fi at best quality) or
imported from files into ImmaScan, and the app shows what this install supports.
Estimate: ~3 h (4 tasks). Actual: (filled at release).

Inputs: probe report `reports/20261210_0112_l3350-probe/report.md`; specs
`plans/archive/20261209_2057_initial-specs/` (01 FR-1..4, 03 data model, 06 API, 07 UI Scan
screen, 02 platform matrix); ADR 0003.

## Rulings (main loop, 2026-12-10)
- **eSCL is driven directly** (httpx, HTTPS, `CompressionFactor` = device minimum,
  `Intent` = Photo, job always finished by reading `NextDocument` until 404). sane-airscan does
  not expose compression, and default JPEG on the L3350 is about quality 60. SANE
  (`scanimage`) stays the path for USB and non-eSCL devices. ADR 0009.
- **Scan bytes are stored as received** (JPEG from eSCL, TIFF/PNG from SANE), never re-encoded.
- **Self-signed TLS:** eSCL devices on the LAN use self-signed certificates. Verification is off
  only for the device URLs the user configured (stored per scanner), never globally.
- **Full schema up front:** t02 adds every table of the data model in one migration, so the
  later milestones (m02–m06, partly in parallel) add no conflicting migrations. A later
  milestone that needs a schema change adds its own migration and is merged in order.
- **Probe images never enter the repo:** test scans stay in `/data/immascan-probe` (outside the
  repo); fixtures are synthetic. The device address goes to `.leak-scan-personal.txt` only.
- **pyvips:** dev environment uses `pyvips[binary]` (bundled libvips, LGPL, dynamic); the image
  uses Debian's libvips.

## Tasks
- **t01 probe (done, main loop):** report above. USB part follows when the cable is connected.
- **t02 data model:** migration `0002` with all tables of 03-data-model (scanners, scans,
  photos, places, people, face_samples, face_embeddings, photo_faces, export_targets, exports,
  export_hashes, geo_packs, geo_names as FTS5, tile_regions, models), ORM models, indexes on
  foreign keys and status columns, tests (migrate up, FK behaviour, FTS5 present).
- **t03 scanning:** eSCL client (capabilities parse, scan job, finish, busy 503 retry with
  backoff, timeout), SANE driver (`scanimage -L/-A/scan` via subprocess, argument lists),
  scanner registry API (`GET /api/scanners`, `POST /api/scanners` manual eSCL URL,
  `GET /api/scanners/{id}/options`, `DELETE`), `POST /api/scans` → job → file under
  `/data/scans/<id>.<ext>` + `scans` row. Tests with a mocked eSCL server and a fake
  `scanimage`. Live check against the L3350 (manual, main loop).
- **t04 import + platform + UI:** `POST /api/imports` (multipart, magic-byte allow-list
  JPEG/PNG/TIFF, size limit `IMMASCAN_MAX_UPLOAD_MB`, pixel limit ~200 Mpx via pyvips header
  read, decode in the worker), `GET /api/scans`, `GET /api/scans/{id}`,
  `GET /api/scans/{id}/preview` (~100 dpi JPEG via pyvips), `GET /api/platform` (arch, SANE
  backends present, USB bus visible, mDNS reachable, scanners found). Web: Scan page (scanner
  picker, add-by-URL, dpi/mode, Scan button with job progress, drop zone, recent scans list
  with previews) and Settings → Platform support (matrix + this install's capabilities).
  README platform matrix. EN + TR strings.
