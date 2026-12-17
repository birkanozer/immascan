# apps/api

FastAPI service (package `immascan_api`, Python 3.14, uv workspace member). SQLAlchemy 2 + Alembic on SQLite WAL, argon2 password hash, signed session cookie, process-pool job dispatcher.

## Commands (repo root)

- Run: `uv run uvicorn immascan_api.main:app --port 8470` (data dir `IMMASCAN_DATA`, default `/data`; set it to a local folder in dev). Migrations run on startup.
- Test: `uv run pytest apps/api/tests -q`; types: `uv run mypy`. Exports tag files with `exiftool` (Debian `libimage-exiftool-perl`, in the image), so tests that export need it: install it, or run `scripts/dev_exiftool.sh` once (copies it from the image into `~/.cache/immascan/exiftool`, which conftest adds to the PATH). Face tests need the SFace weights, which are not in the repo (the image fetches them): run `scripts/dev_models.sh` once (into `~/.cache/immascan/models`, found via `faces.sface_path()`); without them those tests skip with that reason. The same script fetches the orientation models (v1, and the v2 head; `orientation.py` picks one by a benchmark on `orientation_bench/`), the DINOv2 embedding model and the PP-OCRv3 pair for printed border dates (`ocr.py`); `conftest.py` hides those from every test (synthetic prints look alike to DINOv2; without the OCR pair a cut queues no `photo_ocr` job), and a test that needs one points `IMMASCAN_WEIGHTS_DIR` back before `app_client` starts the workers.
- Worker: `uv run python -m immascan_api.worker` runs the dispatcher alone (every kind except `jobs.PINNED`) on the same data dir; it needs a DB the API has migrated. The API then runs with `IMMASCAN_DISPATCH=worker`. Each dispatcher role (`api`, `worker`) bumps a beat in `dispatchers` every `jobs.TICK_SECONDS`; another re-queues a role's jobs only after seeing its beat still for `jobs.STALE_SECONDS` of `time.monotonic()` (never wall-clock), and re-queues its own role's leftovers at start. Destructive handlers call `jobs.owns(s, payload)` right before their final commit and raise `JobLost` when it is false.
- Migrations: hand-written files in `src/immascan_api/migrations/versions/`, kept in step with `models.py`; they run on startup.

## Conventions

- Config comes from `config.Settings.from_env()` (`IMMASCAN_*`); add new settings there. The exception: `IMMASCAN_TARGET_<ID>` export-target declarations (and their `_SECRET_FILE` / `_KEY_FILE`) are read by `exports.provision` at start.
- Routes live in a router module per area (`auth.py`, `jobs.py`) and are included in `main.create_app`. State-changing routes get CSRF from the app-wide `auth.csrf` dependency; protected routers add `auth.require_session`.
- Errors: raise `starlette.exceptions.HTTPException(status, "snake_case_code")`; handlers in `main.py` turn it into problem+json. Never put sentences or submitted input in a response. An error that needs more than its code (an id the UI acts on) raises `scanners.Problem(status, code, **members)`; the members (ids and codes only) join the problem document.
- Job handlers are top-level functions registered in `jobs.HANDLERS` (they run in worker processes).
- `main.WebFiles` serves the web export from `IMMASCAN_WEB_DIR` at `/` when that directory exists; `/api/*` is never served from it.
- Tests: `conftest.py` gives every test its own data dir and blocks DBs outside pytest's tmp area; use `app_client` (logged in, CSRF header) or `anon_client`.
