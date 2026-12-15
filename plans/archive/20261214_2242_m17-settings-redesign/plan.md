# m17 settings redesign: implementation plan

**Goal:** Settings in four tabs, map downloads with live progress and Cancel, help texts next to their fields.
**Spec:** `plans/20261214_2242_m17-settings-redesign/design.md` (read it first).
**Execution (user, 2026-12-14):** Claude and agy together: implementers agy `gemini-4-neon-high` in the branch worktree (no git; main loop commits), per-task reviews Claude Sonnet subagents, final whole-branch review Claude Opus subagent. Estimate 5-7 h. Target v1.11.0.

## Global Constraints

- EN source strings with TR translations (next-intl); the API returns codes, not sentences.
- No Docker control from the app; no new dependency; no migration.
- Accessibility: axe clean at 390 and 1440 px, light and dark, EN and TR; every help line reachable by `aria-describedby`.
- Never hold a partial tile file after a cancel or failure.

## Review Focus

1. Cancel while the region's last chunk is being written: the finished file must not be recorded as a region, and no `.part` file stays. (t02 test)
2. Cancel of a job another dispatcher already re-queued after a restart: the new run must not keep running. (t02 test)
3. Two regions queued, the first cancelled: the second still starts and reports its own progress. (t03 e2e or t02 test)
4. An old bookmark to `/settings/maps` or `/settings/platform` lands on the merged page in the right locale. (t03/t04 e2e)
5. A long Turkish help line on a 390 px phone wraps under its label without overflowing. (t05 e2e)

### t01 mockups — done (approved 2026-12-14)

### t02 job progress and cancel (API)
- `jobs.py`: `report(payload, fraction) -> bool` writes `progress` while this run owns the job (owner guard as in `owns`), throttled to about once a second, returns False when it no longer owns it; `class JobCancelled(JobError)`; `POST /api/jobs/{id}/cancel` (queued or running, kinds in `CANCELLABLE = {"tile_region", "geo_pack"}`, else 409) sets status failed, error `cancelled`, owner NULL, finished_at; `GET /api/jobs` gains an optional `kind` filter.
- `tiles.py`: `_copy` reports bytes done / total after each range request; on a False report raise `JobCancelled`; the existing cleanup removes `.part`; the region row is written only if `owns` holds in that transaction.
- `geo.py`: the pack import reports progress and stops the same way, leaving no partial rows (reuse its failed-import cleanup).
- Tests (pytest): progress written and throttled; cancel queued; cancel running stops at the next report and leaves no file and no region; non-cancellable kind 409; cancel after a re-queue (Review Focus 2); finished job cannot be cancelled (409).

### t03 Places & maps page
- Merge `settings/maps/page.tsx` into `settings/places/page.tsx` in the order of the design; `settings/maps/page.tsx` becomes the client redirect to `/settings/places#maps`; update links in `place-picker.tsx`, `map-picker.tsx` and anything else pointing at `/settings/maps`.
- Download list under the region form: polls `GET /api/jobs?kind=tile_region` while any is queued or running; progress bar (`role="progressbar"` with value), percent and MB, Cancel button; cancelled/failed rows show their state; a finished row disappears into the regions list.
- Place pack downloads get the same progress and Cancel.
- `bun test` for any new pure logic; e2e: redirect lands on the section; queue two regions and cancel the first (Review Focus 3) if the e2e source allows, else a unit test of the list logic.

### t04 Drivers & platform page and tabs
- Merge `settings/platform/page.tsx` into `settings/drivers/page.tsx` per the design; platform page becomes the redirect; `settings-nav.tsx` shows four tabs (titles "Drivers & platform" / "Sürücüler ve platform", "Places & maps" / "Yerler ve haritalar").
- e2e: both old URLs redirect in EN and TR (Review Focus 4).

### t05 help texts and the visual pass
- Every settings form (General's sections, Scanners, Drivers & platform, Places & maps): help text as `<small className="hint" id=…>` directly under the label, the control `aria-describedby` it; one CSS rule for `.hint`.
- e2e/axe at 390 and 1440, light and dark, EN and TR on all four settings pages; no horizontal overflow (Review Focus 5); screenshots to the ledger for the look check.
- Docs: CHANGELOG `[Unreleased]`, README/CLAUDE.md where they name the old pages.
