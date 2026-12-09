# 06 — Interfaces

## Conventions

- JSON over HTTP, base `/api`.
- Errors are RFC 9457 `application/problem+json`.
- Cursor pagination (`?cursor=&limit=`) on lists.
- Long work returns `202` + a job id; poll `GET /api/jobs/{id}`, or use SSE
  `GET /api/jobs/stream`.

## Core HTTP API (v1 sketch; exact schemas come from FastAPI/OpenAPI)

| Area | Endpoints |
|---|---|
| Auth | `GET /api/setup` (is a password set) · `POST /api/setup` · `POST /api/login` · `POST /api/logout` |
| Health | `GET /api/health` (no auth) |
| Scanners | `GET /api/scanners` (SANE list + manual) · `POST /api/scanners` (manual eSCL URL) · `GET /api/scanners/{id}/options` · `DELETE /api/scanners/{id}` |
| Scans | `POST /api/scans` (scan with options → job) · `POST /api/imports` (multipart files → job) · `GET /api/scans` · `GET /api/scans/{id}` · `GET /api/scans/{id}/preview` · `PUT /api/scans/{id}/rects` (edited rects → re-crop job) · `POST /api/scans/{id}/detect` |
| Photos | `GET /api/photos?status=` · `GET /api/photos/{id}` · `PATCH /api/photos/{id}` (rotation, colour, dust, metadata) · `PATCH /api/photos` (batch metadata) · `GET /api/photos/{id}/image?variant=original\|render\|preview` · `GET /api/photos/{id}/dustmask` · `PUT /api/photos/{id}/dustmask` · `DELETE /api/photos/{id}` |
| Faces | `GET /api/photos/{id}/faces` · `POST /api/photos/{id}/faces` (manual box) · `PATCH /api/faces/{id}` (box, person, stage, confirm) · `DELETE /api/faces/{id}` · `GET /api/faces/{id}/suggestions` |
| People | `GET/POST /api/people` · `GET/PATCH/DELETE /api/people/{id}` · `GET /api/people/{id}/samples` · `DELETE /api/samples/{id}` · `DELETE /api/faces-data` (wipe all) |
| Places | `GET /api/geocode?q=` · `GET/POST /api/places` · `PATCH/DELETE /api/places/{id}` |
| Geo data | `GET /api/geo/packs` (available + installed) · `POST /api/geo/packs/{id}` (download → job) · `DELETE /api/geo/packs/{id}` |
| Maps | `GET /api/tiles/regions` · `POST /api/tiles/regions` (name + bbox → extract job) · `DELETE /api/tiles/regions/{id}` · `GET /tiles/{region}.pmtiles` (HTTP range, static) |
| Models | `GET /api/models` · `POST /api/models` (runner URL) · `PUT /api/settings/embedder` (switch → re-embed job) |
| Export | `GET/POST /api/targets` · `PATCH/DELETE /api/targets/{id}` · `POST /api/targets/{id}/test` · `POST /api/exports` (photo ids + target → job) · `GET /api/exports` · `POST /api/cleanup` (manual clear) |
| Settings | `GET/PATCH /api/settings` · `GET /api/platform` (detected capabilities for the support page) |
| Jobs | `GET /api/jobs` · `GET /api/jobs/{id}` · `GET /api/jobs/stream` (SSE) · `POST /api/jobs/{id}/retry` |

## Model runner protocol (core → runner, compose network, no auth)

```
GET  /info    → { id, kind: detect|embed|inpaint, licence, licence_url, input: {...}, ready: bool }
POST /detect  image/png body → { faces: [{ box:[x,y,w,h], score, landmarks:[[x,y]×5] }] }
POST /embed   image/png body (aligned 112 px face) → { model_id, dim, vector: [float] }
POST /inpaint multipart(image, mask) → image/png
```

- A runner implements only the endpoints of its kind.
- Weights download on first start into `/models` (volume). `ready=false` until the
  download is done and the sha256 is verified.

## Embedded metadata written on export (exiftool)

- **Date:** `EXIF:DateTimeOriginal` for exact dates only. Every date also goes to
  `XMP-iptcExt` / `XMP-dc` date text; fuzzy dates are written as text (`circa 1975`).
- **Place:** `GPS:*`, plus `XMP-iptcExt:LocationShown` / `XMP-photoshop:City,Country`
  from the place name.
- **Description:** `XMP-dc:Description`, `EXIF:ImageDescription`, `IPTC:Caption-Abstract`.
- **Keywords:** person names and `ImmaScan` in `IPTC:Keywords`,
  `XMP-lr:HierarchicalSubject` (`People|<name>`) and `XMP-digiKam:TagsList`
  (`People/<name>`).
- **Faces:** `XMP-mwg-rs:RegionInfo` (type `Face`, normalised centre box, name) and
  `XMP-iptcExt:PersonInImage`.
- **Software:** `XMP-xmp:CreatorTool = ImmaScan vX.Y.Z`.

## Scanner side

`scanimage -L`, `scanimage -d <dev> -A` (options), and
`scanimage -d <dev> --resolution N --mode Color --format=tiff|png -o file`. The manual
eSCL device goes into `/data/sane/airscan.conf` (SANE_CONFIG_DIR) under `[devices]`.
