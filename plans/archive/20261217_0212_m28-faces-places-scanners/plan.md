# m28-faces-places-scanners — loose ends

Night run (unattended, user approved 2026-12-17). Branch `feature/m28-loose-ends` from dev.
Items come from BACKLOG m28; their detail from the removed Later lines (m16, m19, m21 reviews).

## Tasks

- t01 **Runner re-key race.** Two re-keys at once (a face batch and a Models page load) raced:
  both passed the "new id free" check and the second insert hit an integrity error, or the loser
  saw the winner's row and reported `runner_pack_taken`. `faces.follow_runner` now takes SQLite's
  write lock (a no-op update of the runner's row) after the network read and before reading what
  to change; 0 rows means the other request re-keyed it, and the row at the same URL is followed.
  This also serialises the settings merges and the re-embed flag (the lock is taken for a
  changed pack, a first threshold, or a pending re-embed flag on a ready pack; the flag is read
  again under the lock). Test: two Sessions, the other
  follow runs inside this one's `/info` read.
- t02 **Model runner image trim.** Delete what the runner never imports from the venv in the build
  stage (test suites, onnxruntime's tools/quantization/transformers, numpy's f2py, the ONNX
  Runtime C library that the pybind module does not link, Pillow's AVIF/WebP/font/CMS modules and
  their bundled libraries), keep licences, notices and dist-info. 476 MB -> 378 MB (amd64).
  Smoke test: a real `InferenceSession` (SFace), a PNG decode and `/health` in the built image.
- t03 **Nearest place prefers class P.** `geo_coords.feature_class` (migration 0013, nullable);
  pack import stores the GeoNames feature class. The closest "place" wins: class P, or (rows
  without a class, packs installed before this version) population > 0 as before; else the
  closest row of any kind.
- t04 **Scanner repair offers the failing SANE way.** When every way fails, the 409
  `scanner_device_missing` problem carries `missing_path` (the first SANE way whose device is
  gone, which `options_for` already knew); the web keeps problem extension members on `ApiError`
  and Settings picks that way, not the first SANE way.
- t05 **mDNS discovery of eSCL scanners.** No new dependency (python-zeroconf is LGPL, the task
  allows only a permissive library): a one-shot mDNS PTR query for `_uscan._tcp` / `_uscans._tcp`
  over a stdlib UDP socket, bounded parser tested on canned packets. `GET /api/scanners/discovered`
  lists found scanners not added yet (address + model); adding still goes through
  `POST /api/scanners` (LAN check, certificate trust, never automatic). Found a real eSCL
  scanner on this host's LAN (amd64, host network), so the matrix says yes for amd64 and
  `pending` for arm64.
- t06 **Duplicates: rotation-invariant hashes.** The new photo is hashed at its four quarter turns
  and the best match against the stored (upright) hashes counts, like the image vectors.
  `restore.hashes()` and the stored format stay (export hash rows cannot be recomputed).
- t07 **Offline map labels.** First plan: fetch Protomaps glyph PBFs at build. Dropped: MapLibre
  6.21 draws label text with the browser's fonts when the style has no `glyphs` URL (style spec:
  "font faces will be determined by the text-font property based on the local environment"), so
  the offline style keeps Protomaps' label layers in the UI language with no download; icons are
  stripped (no sprite), icon-only layers dropped. Checked in Chrome: Latin, Turkish, Cyrillic and
  CJK render; the real style loads without errors.

## Skipped (recorded in BACKLOG)

- Duplicates compare view for different aspect ratios: lives in `components/compare.tsx` and the
  Review page, both owned by the m23/m24 agents tonight; left for after m24.

## Rulings

- R1 mDNS without a library: stdlib query and parser instead of python-zeroconf (LGPL-2.1, not
  permissive) — one-shot query, ~2 s, only when `mdns.possible()`.
- R2 Discovered scanners are suggestions only: the user adds them by the same path as a typed
  address; the platform matrix says yes on amd64 (verified), `pending` on arm64.
- R3 GeoNames rows without a feature class (packs installed before m28) keep the population rule;
  a pack re-download stores the class.
- R4 Turned hashes use the same pHash/dHash limits as upright ones (a quarter turn is exact on a
  square-sampled 32×32 grid, so the distances keep their meaning).
- R5 Offline labels use the browser's fonts (no glyph files fetched or shipped); icons dropped.

## Merge note

- Migration number clash: m26 (export) adds `0012_target_key_provisioned.py`. m28 merges after
  m26, so this branch's migration is `0013_geo_feature_class.py` with `down_revision = "0012"`
  (m26's): on its own, before m26 is merged, this branch has no 0012 and does not migrate.

## Checks beyond the gate

- mDNS: a real eSCL scanner on this host's LAN was found from the host (not from inside the
  container); adding from a found entry was not exercised in a browser.
- Offline labels: one real Protomaps tile (20261216 build, zoom 10) has the `places` layer with
  `name:tr`; the style validates in Chrome; labels were not seen on a downloaded region.
- Image trim: amd64 built and smoke-tested; for arm64 the aarch64 wheels' `readelf -d` NEEDED
  entries name none of the deleted libraries (image not built).
