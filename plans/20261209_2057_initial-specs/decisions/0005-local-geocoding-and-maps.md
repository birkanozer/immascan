# 0005 — Local-first geocoding (GeoNames) and maps (PMTiles), online optional

- Status: accepted (2026-12-09)
- Decision: Geocoding from downloadable GeoNames packs (per country ~1-20 MB, cities500 ~14 MB; CC BY 4.0, attribution) in SQLite FTS5; optional Nominatim URL respecting its usage policy. Maps via MapLibre GL JS: online OSM-style tiles by default (interactive only, attribution), optional offline regions extracted from the Protomaps build (`pmtiles extract --bbox/--region`, ODbL attribution), fonts/sprites self-hosted.
- Consequences: Settings pages for pack/region downloads; attribution shown in map and About page.
