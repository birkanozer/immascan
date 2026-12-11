# m13-review-workflow — plan

Scope: BACKLOG m13 t01-t05. Build order t01, t02, t04, t03, t05 (t05 sits on the t03 viewer and
the t04 cache). One commit per task. User decisions in the brief are binding; this file is the
spec of record.

## t01 Scanners managed in Settings

Today `GET /api/scanners` mirrors `scanimage -L`: it creates, renames and deletes SANE rows on
every call, which cannot coexist with user names and presets.

Data (migration 0006):
- `scanners.presets` JSON, nullable: `{dpi: int|null, mode: "color"|"gray"|"lineart"|null,
  auto_colour: bool|null}` (null = Scan page default: 600 dpi rule, colour, follow the setting).
- SANE rows store their SANE display name in `capabilities = {"make_model": ...}` (eSCL rows
  already carry `make_model`), so `name` is free for the user. The migration backfills
  existing SANE rows from `name`. Existing rows stay configured (no surprise loss).

API (`scanners.py`):
- `GET /api/scanners` is a plain DB read: `{id, kind, name, model, device, presets}`
  (`device` = SANE device string or eSCL URL, shown in Settings so two equal models differ).
- `GET /api/scanners/detected`: SANE devices from `scanimage -L` that are not configured
  (`[{device, model}]`); 502 `scanner_unreachable` when the listing fails.
- `POST /api/scanners`: either `{url, allow_self_signed}` (eSCL, as today) or `{sane_device}`
  (must be in the current listing, else 422 `scanner_not_detected`); optional `name`;
  409 `scanner_exists` for a duplicate.
- `PATCH /api/scanners/{id}`: `{name?, presets?}`; name 1..80 chars after strip; presets
  validated by shape only (dpi 50..9600), not against live options: the scanner may be off.
  The Scan page and `POST /api/scans` already fall back / refuse a stale dpi or mode.
- `DELETE` unchanged (scans do not reference scanners).
- Replug: SANE USB device strings carry bus/device numbers (`libusb:001:004`) that change on
  replug. When `options` for a SANE scanner fails, the API re-binds it to the one detected,
  unconfigured device with the same model (exactly one match, else the error stands).

UI:
- New Settings tab "Scanners" (`/settings/scanners`): configured scanners, each with name,
  device line, preset dpi/mode (choices from the device's options when reachable, else a
  number field and the three modes), auto colour (follow / on / off), Save, Remove (confirm).
  "Add" section: detected USB/driver scanners with an Add button each, and the existing
  "Add by address" dialog for eSCL (moved from the Scan page).
- Scan page: a scanner select (the last one used is remembered in `localStorage`), dpi, mode
  and auto colour start from that scanner's presets and can be changed for this scan. No
  scanners: a link to Settings › Scanners. The page-level colour select moves into each panel:
  the scanner panel's defaults to the scanner preset, the import panel's to "follow the setting".
- Drivers page string "it then shows up on the Scan page" now says it shows up under
  Settings › Scanners.

Tests: registry list/add (SANE + eSCL)/patch/delete, detected list hides configured ones,
preset validation, re-bind on replug, migration backfill (schema test), update of
`test_sane_devices_appear_and_vanish`, `test_sane_scan_job_end_to_end`, exact-JSON asserts.
`lib/scan.ts`: `presetDpi/presetMode` fallbacks under `bun test`.

## t02 Go to Split after a scan

- Setting `auto_split` (default true): `GET/PUT /api/settings/auto_split {enabled}` next to
  `auto_colour`; a checkbox in Settings › General ("Workflow").
- `POST /api/scans` mints the scan id and puts it in the job payload (`scan_id`); `scan_job`
  uses it. A retried or re-queued run reuses the same id: if the scan row already exists the
  run returns at once (a crash after the commit). The device file gets a fresh name per run
  (`scans/<run id>.<ext>`, the row keeps its path as today), so a lost run's cleanup unlinks
  only its own file, never the owner's.
- UI: `JobLine` gets an `onDone` callback; the Scan page navigates to `/split/?scan=<id>` when a
  `scan` job it watches goes from active to done while the page is open and the setting is on
  (scans started here and scans resumed on arrival). Not for imports, failures or jobs that
  were already done at mount. Leaving the page during a scan does not interrupt it (unchanged,
  covered by `test_scan_runs_on_its_own_and_carries_the_colour_choice`).

Tests: payload carries `scan_id`, the row gets that id, a second run with the same payload
keeps one row, the setting round trip and default.

## t04 Render versions (server cache)

- A render is stored as `photos/<id>/versions/<key>.jpg`; `render_path` keeps pointing at the
  current one, so `imaging.render`, the export copy, cleanup and the preview are unchanged.
- `key` = sha256 of the *effective* inputs: pipeline version constant, master path + size +
  mtime_ns (the path is reused on re-cut), rotation, colour reduced to what changes pixels
  (off or strength 0 → "off"; CLAHE off drops `clahe_clip`), dust only when enabled + approved
  + mask present, then the mask's content hash, the method and, for `auto`, whether MI-GAN is
  usable (the same settings give other pixels without the weights).
- `enqueue_render` computes the key; when that version exists it sets `render_path` to it in
  the same transaction (the photo shows as rendered at once), touches its mtime, and still
  queues the render job, which skips `process()` when the file exists and only refreshes the
  hashes, embedding and duplicate fields (rotation changes them). The job writes to a unique
  tmp name per run and renames into place.
- Disk bound: at most `VERSIONS_PER_PHOTO = 6` files per photo (newest by mtime), pruned by the
  render job; the file `render_path` points at is never deleted. Re-cut removes the folder's
  versions (they belong to the old master). A legacy `render.jpg` is removed once a version
  replaces it.
- Retention: setting `render_versions_days` (default 5, 0..365) via
  `GET/PUT /api/settings/render_versions {days}`, in Settings › General. The daily cleanup
  thread drops every version except the current one of photos that are ready or exported and
  whose `updated_at` is older than N days (`updated_at` also moves on metadata edits: "N days
  after the last change of a finished photo"; no new column). Export cleanup removes
  `photos/<id>/` with the photo, versions included.

Tests: toggling a step back hits the cache (`rendered` true in the PATCH answer, no
`process()` call), key collapses (colour off with different strengths), cap keeps the current
file, re-cut purges, prune by age with a `now` parameter, existing tests read `render_path`
from the row instead of `render.jpg`.

## t03 Zoom and loupe in Review

- API: `GET /api/photos/{id}/loupe?x=&y=&size=` returns a JPEG of `size`x`size` px (64..512,
  default 256) at 100 % of the full-resolution render, centred on the normalised point (x, y
  in 0..1, clamped so the window stays inside). Source: the current render file; without one
  409 `render_pending` (never `restore.process()` per request). Sequential crop of the JPEG,
  no full-image array.
- UI (`Compare`): one transformed "stage" holds the original, the processed image (or the
  t05 canvas), the split line and the face layer. Wheel zooms around the pointer (native
  non-passive listener; React's `onWheel` is passive), two-finger pinch zooms, drag pans
  while zoomed. At 1x the split slider takes the drag as today; zoomed, the slider stops
  taking pointers (keyboard still works) and a drag on the photo pans; face boxes keep their
  own drag (they stop propagation). Buttons: zoom in, zoom out, fit, loupe (aria-pressed),
  with keys `+`/`-`/`0`/`l` when no field has focus. The loupe follows the pointer; for the
  keyboard the stage is focusable and its arrows move the loupe point (and pan to keep it in
  view) without browsing photos. Zoom and pan maths in `lib/zoom.ts` with tests.

Tests: loupe window size and position (corner clamp, a quadrant-coloured fixture), size
bounds, 409 without a render; `zoom.test.ts`.

## t05 Instant preview of the global colour steps

- The global chain (stretch, neutral balance, per-channel gamma, then Lab L levels and the
  a/b shift) is not per-channel separable: the Lab steps mix channels, so three 1D curves
  cannot reproduce it. The API sends a 3D LUT instead: `POST /api/photos/{id}/colour/lut`
  with a `ColourIn` body returns `N`³ RGB bytes (`X-Lut-Size`), made by running the real
  `apply_colour` (CLAHE off) on the grid colours, never a re-implementation. `N` is chosen
  by the numpy-vs-`process()` test (start 33; raise if the clamp knees miss the tolerance).
  Strength is applied by the browser (a linear blend with the original, the same formula as
  `process()`), so the strength slider needs no request; every Advanced slider needs a new
  LUT, because later steps are computed from overridden earlier ones.
- `stats()` shrinks the master on every call; a small per-process cache of the shrunken image
  (keyed by path, size, mtime) is shared by the LUT endpoint and `process()`.
- Browser: `lib/lut.ts` applies the LUT with trilinear interpolation to the screen-sized
  original preview in a canvas, while a slider draft is active and until the saved render
  arrives; latest-wins fetches. Local steps (CLAHE, dust, deskew) stay server-side; with CLAHE
  or dust on, the live preview is approximate until the render (from the t04 cache when
  known) replaces it. The equality claim covers global-only settings.
- Tests: the server LUT applied with trilinear interpolation in numpy to the master equals
  `process()` on a fixture within a stated tolerance (mean and max abs difference); endpoint
  shape/validation; a bun parity test of `lib/lut.ts` on a few triples from the numpy side.

## Docs

CHANGELOG (Unreleased), DECISIONS (scanners in Settings, render versions + 3D LUT; replaces
"no stored LUT yet"), README / user guide where behaviour changes, BACKLOG ticks, new error
codes in `errors.ts` and both message files.

## Deviations found while building

- t05: the table is 49³ (353 KB), not 33³: 33 missed the clip knees by up to 5 levels. Against the
  render the preview holds mean < 0.5, p99 <= 2 and max <= 4 levels (tested, with and without a
  paper border), so "equal within rounding" holds on average, not for every pixel.
- t05: an Advanced slider asks for a table only after resting 100 ms (one request per drag pause).
- t04: the cap keeps the six newest versions plus the current one (seven when the current one is
  older than the six). The retention clock is `updated_at`.
- t02: ownership is checked before the scan row is added, so a lost run whose scan id was saved
  by the owner ends as `job_lost` and deletes only its own file.
- t01 (review r1): no silent re-bind; `scanner_device_missing` (409) on options/scan, re-bind by `POST /rebind` (the one missing added row of the model, one unadded device of it) or `PATCH sane_device`.
- Extra: cleanup now also deletes the raw scan's preview (own `fix` commit).
