# 10 — Roadmap

One milestone = one feature cycle (feature-workflow). The maintainer reviews at each exit.

| Milestone | Scope | Exit criteria |
|---|---|---|
| **m0-scaffold** → v0.1.0 | uv workspace (`apps/api`, `apps/model-runner`), Next.js static export in `apps/web` with next-intl EN/TR (static-export mode verified), FastAPI serving the export, SQLite + Alembic, job dispatcher skeleton, password setup/login, multi-arch core Dockerfile, compose example, gate + fixture guard, LICENSE (PolyForm NC 1.0.0), CONTRIBUTING with CLA | Gate green; `docker buildx` builds amd64 + arm64; container starts, setup + login work in EN and TR |
| **m1-scan-probe** | Hardware probe on the Epson L3350 (eSCL capabilities, WSD, USB via free SANE backends, epsonscan2); scanner list/options/scan via `scanimage`; manual eSCL URL; file import; platform capability detection + support page | A real page scanned at the best lossless dpi the device offers (or the limitation documented with the fallback chosen); import works; probe results in `reports/` |
| **m2-split-crop** | Preview generation, print detection, crop editor, deskew, master crops, orientation vote + rotate buttons, before/after component | Synthetic golden tests pass; real 4-print scan splits correctly or is fixed in ≤1 min with the editor; Pi 5 timing measured |
| **m3-restore** | Colour restoration, dust mask + Telea + MI-GAN, non-destructive settings + re-render, duplicate check | Golden colour/dust tests pass; before/after on all steps; duplicate warning works on a rescan |
| **m4-metadata** | Fuzzy dates, place: GeoNames packs + FTS search, Nominatim provider, favourites, map picker (online tiles + PMTiles region download), batch edit, exiftool writer | Metadata round-trip tests; offline geocode + offline map work with no network |
| **m5-faces** | Detect, name, stage, suggestions, people page, sample crops, embedder switch + re-embed, model runner image + InsightFace registry entry | Naming a person on 3 photos yields correct suggestions on others in a test set; model switch keeps all names |
| **m6-export** | Targets: folder, SMB, FTP/FTPS, SFTP, Immich; export jobs; cleanup policies; README Immich face-import hint | Export to each target verified (integration profile); cleanup modes behave per 03-data-model |
| **m7-release-1.0** | README platform matrix final, screenshots from synthetic data, docs, hardening review, e2e | v1.0.0 tagged; decision on going public + GHCR |

## Later (backlog seeds)

- Multi-user.
- Google Photos export (append-only scope, OAuth verification hassle for self-hosters).
- iCloud export (experimental, unofficial pyicloud upload).
- Other scanner brands: test matrix, brand-specific notes.
- Reverse-proxy / internet exposure example with TLS.
- Orientation classifier trained on CC-BY data.
- Embedding-based near-duplicate detection (DINOv2/SigLIP2).
- Splitting faces/processing into a separate worker container.
- Back-side scanning (dropped from v1, may return on request).
