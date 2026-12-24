# ImmaScan

Self-hosted, container-only web app for digitizing old printed photos: scan several prints at once (SANE) or import scans, auto split/crop/deskew/orient, read old backup CDs/DVDs (damaged ones too) with their photos and videos, restore colour and dust, add fuzzy dates, places and people (face recognition with life stages), write EXIF/XMP, export to folder/SMB/FTP/SFTP/Immich. Single user, LAN only; a staging area, not an archive. Runs on Linux amd64/arm64 (incl. Raspberry Pi) and Docker Desktop. Type: web app. Specs: `plans/archive/20261209_2057_initial-specs/`. Decisions: `docs/DECISIONS.md`. Long-lived reference: `docs/`. Reports: `reports/`. Components, each with its own CLAUDE.md: `apps/api` (FastAPI core), `apps/web` (Next.js static export), `apps/model-runner` (model container), `apps/ripper` (Rust program that reads CDs/DVDs); images in `docker/`, compose example in `compose.yaml`.

## Hard rules

- Secrets never in git, never logged. Export-target secrets are encrypted at rest with `/data/secret.key` and are write-only in the API; pre-provisioned secrets come via `*_FILE`.
- Never push, merge or commit to `main` unless asked; `main` is the released version.
- Public repo: every push runs gitleaks and `scripts/leak_scan.py --range origin/<branch>..HEAD` first; a hit stops the push (`leak-scan: allow` only for documented examples).
- Public repo: no real personal photos, faces or names in git (fixtures, docs, screenshots). Images only with a source + licence line in the folder's `SOURCES.md`; the gate enforces it.
- Licence is PolyForm Noncommercial 1.0.0 (GPL-incompatible): GPL tools (exiftool, scanimage) only via subprocess, never link or copy GPL code. ffmpeg is our own LGPL build (`docker/build-ffmpeg.sh`, never `--enable-gpl` or network protocols), also only a subprocess; each release carries its source (release.yml); read https://ffmpeg.org/security.html before a release. Ship only permissive models in the image; non-commercial weights (InsightFace) only via the model runner's user download.
- Never destroy a raw scan before its master crops exist; never mark an export done before the target confirms. Cleanup keeps people, named face samples (with crops and embeddings) and export hashes; unnamed samples go with their photo (data minimisation).
- Every face embedding stores its `model_id`; every face sample keeps its crop (model switch must not lose tagging).
- Never hold a full-resolution page as a NumPy float array (Pi memory); use pyvips + preview.

## Stack and commands

- Python (uv workspace: `apps/api`, `apps/model-runner`), FastAPI, SQLAlchemy 2, Alembic, SQLite WAL, pyvips, OpenCV headless, onnxruntime CPU; Next.js static export on Bun with next-intl EN/TR, PrimeReact, TanStack Query, MapLibre; ffmpeg/ffprobe for videos (tests need `scripts/dev_ffmpeg.sh` once). Versions pinned at m0 (`.python-version`, `.bun-version`).
- Rust (`apps/ripper`): no host toolchain, `scripts/cargo.sh <args>` runs the pinned container; permissive crates only (`deny.toml`).
- Tests: SQLite in pytest tmp dirs (no shared DB); frontend logic via `bun test`; Playwright e2e and export integration tests outside the gate. No Makefile.
- Images: core multi-arch (amd64/arm64, Debian slim), model runner, and `immascan-drivers` (a watcher next to the app that prepares Epson Scan 2 from the user's own uploaded files within seconds; holds no Epson files, so it is published like the others), and `immascan-ripper` (reads a CD/DVD drive on the server; on by default, idle without a drive, `IMMASCAN_DISC_READER=0` turns it off).

- Dev server = `docker compose -f compose.dev.yaml up -d --build` (project `immascan-dev`, port 8480, data under `${IMMASCAN_DEV_DIR:-/data/immascan-dev}`, includes the model runner; production is `deploy/compose.yaml`, never edited for dev).

## Conventions

- `shortcut: <the limit>, <when to upgrade>` comment marks a deliberate corner.
- Repo prose English; UI strings English source with Turkish translation via next-intl; the API returns codes, not sentences.
- UUIDv7 ids, UTC timestamps, RFC 9457 errors, cursor pagination, long work = job (202 + job id).
- Processing is non-destructive: settings stored, output re-rendered from the master crop.

## Workflow

Feature work follows the global **`feature-workflow`** skill (`~/.claude/skills/`). Keys it reads:

- gate: uv run ruff check . && uv run ruff format --check . ::: uv run mypy ::: uv run pytest -q -n 6 --dist load ::: (cd apps/web && bun run lint && bun run typecheck && bun test) ::: uv run python scripts/check_fixtures.py && uv run python scripts/leak_scan.py ::: scripts/cargo.sh fmt --check && scripts/cargo.sh clippy --all-targets -- -D warnings && scripts/cargo.sh clippy --target x86_64-pc-windows-gnullvm --workspace --lib --bins --examples -- -D warnings && scripts/cargo.sh clippy --target x86_64-pc-windows-gnullvm -p ripper-core --lib --profile test -- -D warnings && scripts/cargo.sh test && scripts/cargo.sh deny check licenses
- quick: uv run ruff check {files} ::: uv run pytest -q -x {tests}   # web tasks: (cd apps/web && bun test <file>)
- version-files: none
- plan-naming: stamped             # plans/<STAMP>_<slug>/, STAMP = date -u +%Y%m%d_%H%M at creation
- plans-after-ship: archive        # move the folder unchanged to plans/archive/
- ledger: .progress/
- notes: BACKLOG.md `## Milestones` is the living roadmap (seeded from `plans/archive/20261209_2057_initial-specs/10-roadmap.md`); milestones are named mNN-<slug> (m0 shipped as `m0-scaffold`, next is m01); the maintainer reviews at each milestone exit.
- notes: tests, lint and gates run through the global `test-running` skill: a delegate runs them, log to a file, short tracebacks, one-line summary to the main loop; ` ::: ` steps in the gate run in parallel (`gate-par.sh`). xdist is on in the gate (`-n 6 --dist load`, measured in `reports/20261217_0607_test-bench/`); `quick` runs stay serial (no containers, SQLite with a data dir per test).
- notes: users get releases as container images (local `docker buildx bake` until the repo goes public, then GHCR); no server deploy; promote only when asked.
