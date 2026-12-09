# 02 — Architecture

## Shape

```
┌──────────────────────── immascan (core container, amd64/arm64) ───────────────────────┐
│  FastAPI (uvicorn, 1 process)                                                         │
│   ├─ /api/*            REST (06-api.md)                                               │
│   ├─ /                 static Next.js export (apps/web/out)                           │
│   ├─ job dispatcher    asyncio task: claims jobs from SQLite, runs them in a          │
│   │                    ProcessPoolExecutor (workers = IMMASCAN_WORKERS, default 1)    │
│   └─ pipelines         scan · split · deskew · orient · colour · dust · dedupe ·      │
│                        faces · metadata write · export                                │
│  Subprocess tools      scanimage (SANE + sane-airscan), exiftool                      │
│  In-process models     YuNet, SFace, MI-GAN (onnxruntime CPU)                         │
│  /data volume          immascan.db (SQLite WAL) · scans/ · photos/ · faces/ ·          │
│                        geo/ (GeoNames packs) · tiles/ (PMTiles) · models/             │
└───────────────────────────────────────────────────────────────────────────────────────┘
        │ HTTP (optional, per model)                    │ SMB / FTP / SFTP / Immich API
┌───────┴─────────────────────────┐              ┌──────┴──────────┐
│ immascan-model (runner image)   │  × N         │ export targets  │
│ IMMASCAN_MODEL=insightface-...  │              └─────────────────┘
│ weights → own volume, 1st start │
└─────────────────────────────────┘
```

Single user, LAN only. One process tree; no Redis, no Postgres, no broker.

## Components

| Path | What |
|---|---|
| `apps/api/` | FastAPI app `immascan_api`: routers, services, pipelines, job dispatcher, Alembic migrations (SQLite) |
| `apps/web/` | Next.js App Router + TypeScript on Bun, `output: 'export'`; next-intl EN/TR; TanStack Query; PrimeReact; MapLibre GL JS + pmtiles protocol |
| `apps/model-runner/` | Small FastAPI app + onnxruntime; one model per container via `IMMASCAN_MODEL`; model registry (id → weights URL, sha256, licence, I/O spec) |
| `docker/` | `Dockerfile` (core, multi-stage: bun build → python slim), `Dockerfile.model-runner`, `Dockerfile.epsonscan2` (user-built amd64 variant) |
| `compose.yaml` | Example: core + commented optional model runners; Linux variant with `network_mode: host` for mDNS |

## Processing pipeline

1. **Ingest** (scan or import): pyvips loads the page and writes `scans/<id>.tif`, then
   builds a ~100 dpi preview. The full page never becomes a NumPy float array.
2. **Split** (preview, OpenCV): lid-colour model, gradient and shadow edges, contours,
   `minAreaRect`, watershed or gap split for touching prints. Rects are scaled back to
   full res and stored. The user edits them in the crop editor.
3. **Crop + deskew**: per rect, pyvips extracts the region from the full-res scan, rotates
   once (detection angle plus edge refinement) and writes the master crop
   (`photos/<id>/master.tif`, 16-bit when the source is).
4. **Orient**: run YuNet on 4 rotations of a downscaled crop, vote; no faces → `unsure`.
5. **Colour** (on a downsampled copy): compute per-channel stats, build a LUT, apply it to
   full res.
6. **Dust** (opt-in): top-hat / median-diff mask; the user approves; inpaint with Telea
   for small defects and MI-GAN tiles for larger ones.
7. **Dedupe**: pHash + dHash of the oriented result, compared against `photos` and
   `export_hashes`.
8. **Faces**: YuNet detects; the face is aligned and cropped (112 px, kept as a sample
   crop); the configured embedder embeds it; suggestions come from brute-force cosine
   over all samples of the active model (NumPy; thousands of samples is trivial).
9. **Render**: master + stored settings → `photos/<id>/render.jpg` and a preview. Steps
   are idempotent; changing a setting re-renders.
10. **Export**: copy the render (and optionally the master) to a temp file; exiftool writes
    the metadata; upload; on target confirmation mark exported; apply the cleanup policy.

## Stack choices (versions pinned at m0 after a current-stable check)

- **Python** (pinned in `.python-version`), uv workspace.
- **FastAPI**, SQLAlchemy 2, Alembic, **SQLite** (WAL).
- **Images:** pyvips (libvips, LGPL, dynamic), opencv-python-headless + contrib for
  `xphoto`, onnxruntime (CPU), imagehash, numpy.
- **Base image:** Debian slim, not Alpine; onnxruntime has no musl wheels.
- **Export protocols:** smbprotocol (SMB), ftplib (stdlib, FTP/FTPS), paramiko or asyncssh
  (SFTP), httpx (Immich).
- **Separate programs:** exiftool (Debian package, Perl, GPL/Artistic) and scanimage
  (sane-utils, GPL). Called by subprocess only, never linked: our licence is
  GPL-incompatible.

Deviation from the house web profile (ADR-0002): SQLite instead of PostgreSQL, a static
Next.js export served by FastAPI instead of a Next.js server, one container instead of
api/web/db.

## Scanning

- **Path:** SANE via `scanimage` subprocess.
  - Backends in the image: sane-airscan (eSCL/WSD) plus the stock sane-backends.
  - Discovery: Linux uses `network_mode: host` + mDNS. Elsewhere the user adds a manual
    eSCL URL, which ImmaScan writes into `airscan.conf` (`[devices]`, discovery off).
- **epsonscan2:** `Dockerfile.epsonscan2` extends the core image with Epson's packages,
  which the user downloads. amd64 only; never published by us (Epson EULA covers the
  network plugin).
- **Status: unverified on the reference device (Epson L3350).** The m1 milestone is the
  hardware probe. Import stays the guaranteed path.

## Platform matrix (draft, README + in-app)

| | Linux amd64 | Linux arm64 (Pi 4/5) | macOS Docker Desktop | Windows Docker Desktop |
|---|---|---|---|---|
| File import | yes | yes | yes | yes |
| eSCL network scan, mDNS discovery | yes (host net) | yes (host net) | no | no |
| eSCL network scan, manual URL | yes | yes | yes | yes |
| USB scan (free SANE backends) | yes (`/dev/bus/usb`) | yes | no | no |
| epsonscan2 variant | yes (user-built) | no (no aarch64 build) | no | no |
| Optional model runners | yes | yes (RAM permitting) | yes | yes |
