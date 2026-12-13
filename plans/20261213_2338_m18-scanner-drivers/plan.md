# m18-scanner-drivers — broader, more automatic driver setup (v1.7.0)

Source of truth for scope: BACKLOG `m18-scanner-drivers` (t01–t05 and its Rulings line). This
plan adds the decisions and the shape; the implementer picks the route.

## Today
- `apps/api/src/immascan_api/drivers.py` (upload, allowlist check, licence, network IPs, retry),
  `drivers_allowlist.json` (only Epson Scan 2 6.7.94 bundle + source), `drivers_prepare.py`
  (unpack bundle on amd64 / build source on arm64), `docker/Dockerfile.drivers`; compose service
  `drivers` is one-shot (`restart: "no"`, `network_mode: none`, uploads `:ro`, writes volume
  `drivers`), the app mounts the volume read-only. UI: `settings/drivers`.
- A user had to run `docker compose up -d` after an upload. Rejections say only "not an official
  file ImmaScan recognises".

## Decisions (user, 2026-12-14)
- Each brand links to its own official driver site; Epson: https://download-center.epson.com/search/.
- Official Epson versions that lack the connected model are accepted, with a clear
  "does not support your <model>" warning. Epson blocks automated lookups, so "newest version"
  = the newest version ImmaScan's allowlist knows, named next to the link.
- Other brands (HP hplip, Canon, Brother brscan): structure + research + links only; real support
  later, tested with users who own those scanners.
- No `docker compose up` after an upload (t05): the `drivers` service becomes a long-running
  watcher with the same isolation (no network, uploads read-only, writes only the volume,
  read-only root fs, no root). It prepares a new allowlisted upload right away and re-checks by
  hash on start; the app picks the driver up at the next scan (scanimage re-reads backends).
  Compose changes ship via the image's compose copy (update script already syncs it).

## Shape
- Allowlist v2: entries carry brand, product, version, arch, kind (bundle / source / core deb /
  plugin deb), sha256, size, supported USB ids/models; several versions per arch. A script
  (`scripts/driver_allowlist_add.py <file>`) reads a genuine release (hash, size, model list from
  the package's own data) and prints the entry for a reviewed commit. Include 6.7.80
  (sha256 e403d833…0f01, 28,756,076 bytes; get the full hash from the user's upload under
  /data/immascan/data/drivers or the file the user gave; never commit Epson files).
- Inner packages: accept the core and plugin `.deb` from inside the bundle by allowlisted hash.
- Rejection reasons as API codes (RFC 9457) with UI text EN/TR: unknown file, folder/archive view
  (Windows hint: drag the downloaded file, not the opened folder), known file but unsupported
  version/arch, known version without the connected model.
- Model support: show which versions support which models before upload; detect the connected
  scanner (USB id via the SANE/USB listing the app already has; eSCL model name) and say which
  file to get.
- Brand structure: a brand entry (name, driver site URL, status: supported / planned) drives the
  page; Epson is the only supported one. `reports/<STAMP>_scanner-brands/report.md`: per brand,
  driver name, licence, redistributable or user-upload only, arch support, Linux CLI.

## Done when
- Upload → prepared → usable without any compose command (verify on the dev compose).
- All rejection cases tested; allowlist script tested on the real 6.7.94 and 6.7.80 bundles
  (files stay outside git); live check with the L3350 over USB on the dev compose.
- README driver section and in-app texts updated; CHANGELOG; BACKLOG m18 removed.
