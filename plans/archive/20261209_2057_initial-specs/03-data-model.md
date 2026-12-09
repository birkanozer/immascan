# 03 — Data model

SQLite at `/data/immascan.db` (WAL). Ids are UUIDv7 text. Timestamps are UTC ISO-8601
text. Files live under `/data`; rows hold relative paths.

## Tables

**settings**: `key` PK, `value` JSON. It holds the password hash, locale, cleanup
policy (`auto | manual | after_days`), `cleanup_days`, JPEG quality, filename template,
stage thresholds, active embedder model id, geocoder config, map config.

**scanners**: `id`, `name`, `kind` (`sane` | `escl_manual`), `sane_device` or `url`,
`created_at`.

**scans**: one row per scanned or imported page.
- `id`, `source` (`scan` | `import`), `original_name`, `path`, `dpi`, `width`, `height`,
  `bit_depth`, `status` (`new` | `split` | `done`), `created_at`.

**photos**: one row per print cut out of a scan.
- Identity and crop: `id`, `scan_id` FK, `index`, `rect` JSON (cx, cy, w, h, angle in
  scan px), `master_path`.
- Processing settings: `rotation` (0/90/180/270), `orientation_unsure` bool,
  `deskew_deg`, `colour` JSON (enabled, strength, params), `dust` JSON (enabled,
  mask_path, method).
- Output: `render_path`, `phash`, `dhash`, `duplicate_of` (photo id or export_hash id),
  `duplicate_level`.
- Metadata:
  - Date: `date_kind` (`exact` | `month` | `year` | `season` | `decade` | `range` |
    `none`), `date_from`, `date_to`, `date_text` (as entered).
  - Place: `place_name`, `lat`, `lon`, `place_id` FK favourite (nullable).
  - `description`.
- Status: `status` (`processing` | `review` | `ready` | `exported`), `exported_at`,
  `created_at`, `updated_at`.

**places**: favourite places.
- `id`, `name`, `lat`, `lon`, `source` (`geonames` | `nominatim` | `map`),
  `source_ref`, `created_at`.

**people**: `id`, `name` (not unique: two relatives can share a name; the UI disambiguates
by note), `note`, `birth_year` (nullable), `created_at`.

**face_samples**: persistent, survives cleanup.
- `id`, `person_id` FK (nullable = unnamed), `stage` (`childhood` | `youth` |
  `adulthood` | `unknown`).
- `crop_path`: aligned 112 px face crop under `/data/faces/`.
- `source_photo_id`: nullable, set to null on cleanup. `created_at`.

**face_embeddings**: `sample_id` FK, `model_id`, `vector` (float32 blob), PK
(`sample_id`, `model_id`). Switching the active model triggers a re-embed job over all
crops.

**photo_faces**: faces on photos still in ImmaScan.
- `id`, `photo_id` FK, `box` JSON (normalised x, y, w, h on the oriented photo),
  `sample_id` FK, `confirmed` bool.
- One face box creates one sample. Cleanup deletes photo_faces, and sample rows keep
  their crop.

**export_targets**: `id`, `kind` (`folder` | `smb` | `ftp` | `sftp` | `immich`), `name`,
`config` JSON (host, path, user). Secrets live in `secret` (encrypted with an app key
from `/data/secret.key`, created on first start, never logged or returned by the API).

**exports**: `id`, `photo_id` FK, `target_id` FK, `status` (`queued` | `running` | `done` |
`failed`), `attempts`, `error`, `remote_ref`, `finished_at`.

**export_hashes**: `id`, `phash`, `dhash`, `exported_at`, `label`. Lets dedupe keep
working after cleanup.

**jobs**: `id`, `kind`, `payload` JSON, `status` (`queued` | `running` | `done` |
`failed`), `progress`, `error`, `created_at`, `started_at`, `finished_at`. On start,
`running` rows from a crash go back to `queued`.

**geo_packs**: `id` (e.g. `TR`, `cities500`), `downloaded_at`, `rows`. The GeoNames
names live in an FTS5 table `geo_names` (name, ascii, alt names, admin1, country, lat,
lon, population).

**tile_regions**: `id`, `name`, `bbox`, `path`, `bytes`, `downloaded_at`.

**models**: `id`, `kind` (`detect` | `embed` | `inpaint`), `location` (`builtin` |
`runner`), `url`, `licence`, `healthy_at`.

## Files

```
/data/immascan.db  /data/secret.key
/data/scans/<scan_id>.tif
/data/photos/<photo_id>/{master.tif, render.jpg, preview.jpg, dustmask.png}
/data/faces/<sample_id>.png
/data/geo/<pack>.zip   /data/tiles/<region>.pmtiles   /data/models/<model_id>/
```

## Cleanup rules

- **When it runs:** `auto` runs right after an export is confirmed. `after_days` runs
  daily for photos with `exported_at` older than N days. `manual` waits for the user's
  "clear exported" action.
- **A photo is removed:** its files and row; its photo_faces (setting
  `face_samples.source_photo_id` to null); and its scan once no photos of that scan remain.
- **Always kept:** people, face_samples (with crops), face_embeddings, export_hashes,
  places.
