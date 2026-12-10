# m04-metadata — plan

Outcome: each photo gets a (fuzzy or empty) date, a place (typed + geocoded offline, favourite,
or picked on a map) and a description, editable one by one or in batches, and written into the
exported file as EXIF/XMP. Estimate: ~4 h (4 tasks). Actual: (filled at release).

Inputs: specs `plans/archive/20261209_2057_initial-specs/` (01 FR-20..26, 03 photos/places/geo
tables, 06 Places/Geo/Maps endpoints + embedded metadata list, 07 Review panel + Settings
Places/Maps); ADR 0005; research `reports/20261209_2057_research-platform/report.md` §3–4, 7–8.
Schema exists (m01/t02, migration 0002, `geo_names` FTS5 with `pack`).

## Rulings
- Runs in parallel with m02/m06 on its own branch off the m01 schema; it adds no migration
  unless unavoidable (then 0003+, merged in order).
- Review screen is m02's. m04 ships a self-contained metadata panel component + Settings pages;
  the panel is mounted into the Review screen when m02 lands (whichever merges second wires it).
- GeoNames download from the official dump server (download.geonames.org) on user action only;
  stored under `<data>/geo/`; import streams the zip into FTS5 in batches (Pi memory).
- Online tiles default: OpenFreeMap (no key; policy allows apps) with OSM attribution; offline
  regions: PMTiles extracts downloaded from a user-configurable URL (default: the Protomaps
  build) via HTTP range requests (`pmtiles` Python library or a minimal range reader).
- exiftool via subprocess, never a shell; tags go in a `-json=` import file (an argfile cannot carry
  newlines); date rules per 06-api, except: seasons, decades and ranges are written as a keyword
  (e.g. `1970s`), because XMP date tags are typed and reject free text (accepted by the maintainer).
- Nominatim provider: off by default; 1 req/s, identifying User-Agent ("ImmaScan/<version>"),
  results cached in `places`-independent cache table or memory.

## Tasks
- t01 dates + description + batch: date parser/formatter (exact, month, year, season, decade,
  range, none; EN + TR input forms), `PATCH /api/photos/{id}` and `PATCH /api/photos` metadata
  fields, empty-date reminder flag in photo payload; web metadata panel (date input with
  preview text, description) + bun tests for parsing.
- t02 geocoder: GeoNames packs list/download/import/delete (job), FTS search with ranking
  (population, prefix match, admin/country display), Nominatim provider, favourites CRUD,
  `GET /api/geocode?q=`; Settings → Places page.
- t03 maps: MapLibre GL picker (click to set, drag pin) in the panel, online tiles + attribution,
  offline regions: list/estimate/download (bbox or country) job + serve `/tiles/<region>.pmtiles`
  with HTTP range; Settings → Maps page.
- t04 writer: `metadata.write(src, dst, photo, people)` using exiftool (dates, GPS, location
  names, description, keywords incl. digiKam/lr hierarchical, MWG face regions + PersonInImage,
  CreatorTool), round-trip tests reading back with `exiftool -j`; exiftool present in the dev env
  check (skip with clear marker if missing, image has it).
