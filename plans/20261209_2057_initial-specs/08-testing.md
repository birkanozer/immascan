# 08 — Testing

## Levels

- **API / unit (pytest):**
  - Services, pipelines and routers.
  - SQLite in a temp dir per test, no shared DB; the conftest refuses a DB path outside
    the pytest tmp dir.
- **Image pipeline (pytest, golden checks):**
  - Synthetic pages generated in tests: coloured rectangles and gradient "photos" at
    known positions and angles on lid-coloured backgrounds, touching pairs, white-bordered
    prints.
  - Assertions: rect IoU ≥0.95, angle error ≤0.5°, orientation recovered on synthetic
    faces where available.
  - Colour: a known fade (channel scale + yellow cast) applied to a test image gets
    reversed within a ΔE tolerance.
  - Dust: synthetic specks detected with recall ≥0.9.
- **Faces:** model-dependent tests use public-domain face images listed in
  `tests/fixtures/SOURCES.md`; marked `@pytest.mark.models`, skipped when weights are
  absent.
- **Metadata round-trip:** write with exiftool, read back with exiftool `-j`; assert
  dates, GPS, MWG regions and keywords.
- **Export:**
  - Folder target with a tmp dir.
  - SFTP/FTP/SMB against throwaway containers in an integration profile (outside the gate).
  - Immich with a mocked HTTP server (httpx MockTransport).
- **Web:** `bun test` for pure logic (date parsing/formatting, stage suggestion, rect
  maths, i18n key parity EN↔TR).
- **E2E (Playwright, outside the gate):** import a synthetic scan → split → review → export
  to folder.
- **Hardware (manual, per release):** scan a real page on the reference scanner; recorded
  in the release notes, never committed as an image.

## Gate (one local command)

```
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q \
  && (cd apps/web && bun run lint && bun run typecheck && bun test) \
  && uv run python scripts/check_fixtures.py
```

`check_fixtures.py` fails when any image under `tests/fixtures/` or `docs/` is not listed
with a source and licence in its folder's `SOURCES.md`. That keeps real family photos out
of the public repo.

## Release checks

- Multi-arch image build (`docker buildx --platform linux/amd64,linux/arm64`) succeeds.
- Core image starts on arm64 (Pi or qemu) and `/api/health` returns ok.
- Platform matrix in README matches `/api/platform` output on Linux.
- Manual hardware scan on the reference device.
