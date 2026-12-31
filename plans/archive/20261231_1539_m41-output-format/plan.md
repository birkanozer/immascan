# m41 plan

Estimate: 3 tasks, about 1.5 h (actual: about 1.5 h, slowed by a loaded machine). t01 and t02 run side by side on the contract below.

- t01 API: migration 0021, presets, scan guard, connection endpoint, export formats with PNG
- t02 web: Albums, Scan and Export pages, connection line, EN/TR texts
- t03 docs: README and compose (USB bus as a live mount), CHANGELOG, DECISIONS, BACKLOG

## Contract

- `Format = Literal["jpeg", "tiff", "png"]`
- `AlbumPresets.export_format: Format | None = None`
- `POST /api/scans` body: `export_format: Format | None = None` (None: follow the album)
- `ScanOut` adds: `export_format: Format | None`, `file_format: "jpeg" | "png" | "tiff"` (from the stored file's suffix),
  `path_label: PathLabel | None` (the way it went), `fallback_from: PathLabel | None` (the first way that was not reachable)
- `POST /api/exports` `options.format: Format | None = None` (None: per photo, as set)
- `GET /api/scanners/{id}/connection` -> `{"active": PathLabel | None, "lossless": bool, "missed": [PathLabel, ...],
  "lossless_way": bool}`. Ways are tried in preference order; `active` is the first that answers, `missed` the ones before it
  (all, when none answers), `lossless` whether the active way gives a lossless file, `lossless_way` whether any way of
  this scanner does (so the page can tell that TIFF/PNG would be refused now).
- Error code `scanner_lossless_unavailable`: 409 from `POST /api/scans`, or the error of the scan job.
