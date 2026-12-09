# m0-scaffold — plan

Design input: `plans/20261209_2057_initial-specs/` (02-architecture, 04-security, 08-testing,
09-deployment, ADR 0001/0002). Exit: gate green; `docker buildx` builds amd64 + arm64;
container starts, setup + login work in EN and TR. Ships as v0.1.0.

Pinned toolchain (checked 2026-12-09): Python 3.14, uv 0.13, Bun 1.4.2. Libraries at their
current releases (FastAPI 0.166, SQLAlchemy 2.1, Alembic 1.20, Next 16.5, next-intl 4.17,
PrimeReact 11, TanStack Query 5). Debian slim base (onnxruntime has no musl wheels).

Done before tasks: `LICENSE.md` (PolyForm NC 1.0.0 + Required Notice). (A project icon was drafted, rejected by the user and removed; no icon in m0.)

## Tasks (subagent-driven, sequential)

### T1 — Python workspace + API skeleton + fixture guard
- Root `pyproject.toml`: uv workspace (`members = ["apps/api", "apps/model-runner"]`,
  `package = false`, version `0.0.0`), dev group (pytest, pytest-asyncio, httpx, ruff, mypy),
  ruff (line 100, py314, select E,F,I,UP,B,SIM,RUF), mypy strict on both `src` dirs, pytest
  (`testpaths = ["apps/api/tests", "apps/model-runner/tests", "scripts/tests"]`,
  `asyncio_mode = "auto"`, `-q`). `.python-version` = 3.14.
- `apps/api/src/immascan_api/`: `main.py` (app factory `create_app()`), `config.py`
  (env: `IMMASCAN_DATA` default `/data`, `IMMASCAN_PORT` 8470, `IMMASCAN_WORKERS` 1,
  `IMMASCAN_MAX_UPLOAD_MB` 500, `IMMASCAN_LOG_LEVEL`), `GET /api/health` → `{"status":"ok","version":...}`,
  RFC 9457 problem handler for HTTPException + validation errors.
- `apps/model-runner/src/immascan_model_runner/`: FastAPI app with `GET /info` (id from
  `IMMASCAN_MODEL`, `ready: false`, kind/licence null until registry exists) and `GET /health`.
- `scripts/check_fixtures.py`: every image file (png, jpg, jpeg, tif, tiff, webp, gif, heic)
  under `apps/*/tests/`, `tests/`, `docs/` must appear by filename in a `SOURCES.md` in the same
  folder with a licence; exit 1 listing offenders.
  Test in `scripts/tests/`.
- Tests: health, problem+json shape, runner /info, fixture guard pass/fail.

### T2 — SQLite + Alembic + job dispatcher
- SQLAlchemy 2 engine on `<data>/immascan.db`, pragmas on connect: `journal_mode=WAL`,
  `foreign_keys=ON`, `busy_timeout=5000`. UUIDv7 ids (stdlib `uuid.uuid7` in 3.14), UTC
  ISO timestamps.
- Alembic (sync, SQLite batch mode) with first migration: `settings`, `jobs` only (other tables
  arrive with their milestones). Migrations run on app start (lifespan).
- Job dispatcher: lifespan-started asyncio task; claims `queued` jobs atomically, runs a
  registered handler (`kind → callable`) in a `ProcessPoolExecutor(IMMASCAN_WORKERS)`,
  records progress/error/finished_at; on start resets `running` → `queued`. Handler registry
  with one `noop` kind for tests. `GET /api/jobs`, `GET /api/jobs/{id}`, `POST /api/jobs/{id}/retry`.
- Test guard: conftest gives each test a tmp data dir; refuses a DB path outside pytest's tmp.
- Tests: migration creates tables, WAL on, crash recovery, noop job runs to done, failing job
  records error, retry.

### T3 — Auth
- `GET /api/setup` (`{"password_set": bool}`), `POST /api/setup` (only while unset; min 8 chars),
  `POST /api/login`, `POST /api/logout`. argon2id (argon2-cffi). Hash in `settings`.
- Session: signed cookie (itsdangerous or stdlib hmac) keyed by `<data>/secret.key`
  (32 random bytes, created 0600 on first start), HttpOnly, SameSite=Strict, Secure when
  request is https, 30-day expiry.
- CSRF: state-changing requests require header `X-ImmaScan: 1`.
- Login rate limit: 5 failed attempts / minute / client IP, in memory.
- All `/api/*` except health, setup (GET/POST), login require a session (dependency).
- Tests: setup once only, login ok/fail, rate limit, CSRF header required, protected route
  401 without session, secret.key permissions.

### T4 — Web shell
- `apps/web`: Next.js App Router + TS, Bun (`packageManager` = `bun@1.4.2`, `.bun-version`),
  `output: 'export'`, `trailingSlash: true`, images unoptimized. next-intl EN/TR **without
  middleware** (static export): locale segment `[locale]` with `generateStaticParams`
  + `setRequestLocale`, root `/` redirects client-side to saved locale or browser language.
  Verify against current next-intl docs (context7); if not workable, client-side provider
  and record the ruling.
- PrimeReact + TanStack Query. Pages: Setup (first run), Login, App shell with nav
  (Scan, Review, People, Export, Jobs, Settings — empty placeholders), EN|TR switch,
  logout. API client sends `X-ImmaScan: 1` and credentials. No icon (rejected); plain-text header.
- Scripts: `lint`, `typecheck`, `test` (`bun test`: i18n key parity EN↔TR, locale pick
  logic), `build`. Commit the generated `AGENTS.md` block if `next dev` creates one.
- FastAPI serves `apps/web/out` (when present) at `/` with SPA-safe static handling; API
  under `/api` unaffected.
- A11y: labelled inputs, visible focus, keyboard nav.

### T5 — Containers
- `docker/Dockerfile`: stage 1 `oven/bun` builds web export; stage 2 `python:3.14-slim-<debian>`
  with apt `libvips42`, `sane-utils`, `sane-airscan`, `libimage-exiftool-perl`, uv-installed
  api package; non-root uid 10001; `EXPOSE 8470`; healthcheck; `CMD` uvicorn. Base images
  pinned by digest. `docker/Dockerfile.model-runner`. `docker-bake.hcl` with both images,
  platforms `linux/amd64,linux/arm64`.
- `compose.yaml`: core service (bridge, `8470:8470`, `./data:/data`), commented Linux
  host-network + USB variant, commented model-runner example; hardening per 09-deployment.
- Verify: amd64 build + run + `/api/health` + setup/login in browser (Playwright).
  arm64 build needs qemu binfmt on the build host (see open item).

### T6 — Docs
- Per-component `CLAUDE.md` (`apps/api`, `apps/web`, `apps/model-runner`) with stack and
  commands; root CLAUDE.md component list; README: quick start (compose), status;
  `CONTRIBUTING.md` with CLA text (grant of copyright licence incl. right to relicense,
  DCO-style sign-off line); CHANGELOG `[Unreleased]`.

## Open item
- arm64 image build on this host needs `tonistiigi/binfmt --install arm64` (privileged,
  changes host binfmt). Ask before running.
