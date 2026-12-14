# m16 Editor Layout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rebuild the Review screen as a photo editor (desktop: photo left, tabbed tool panel right, filmstrip below; phone: sticky photo, tab strip, short panel, bottom bar), fix the parked Review items, and replace place picking with one search + map panel that saves at once with Undo.

**Architecture:** `review/page.tsx` becomes a layout shell laid out by CSS grid with one breakpoint; the existing panels (`ColourControls`, `DustControls`, `MetadataPanel` pieces, `FaceEditor`/`FacePanel`, `AlbumMove`) move into an ARIA tab panel largely unchanged. One new API endpoint, `GET /api/places/nearest`, answers map clicks (offline pack first, Nominatim reverse second).

**Tech Stack:** Next.js static export (Bun), React, TanStack Query, next-intl EN/TR, MapLibre, PrimeReact where already used; FastAPI + SQLite FTS5 (`geo_names`) on the API side.

**Spec:** `plans/20261214_1037_m16-editor-layout/design.md` (read it first; it records every decision and the builder-check answers).

**Estimate:** 7–9 h including reviews (t01 done in the brainstorm).

## Global Constraints

- Every new UI string in `apps/web/messages/en.json` and `tr.json`; the API returns codes, not sentences.
- No new dependency (web or API) unless a house component or the platform cannot do it; say so first if one seems needed.
- One component tree for desktop and phone; layout by CSS only. Breakpoint about 900 px (builder states the final value).
- Review uses the full window width with the same side padding and header alignment as the other screens.
- Existing shortcuts keep working: Ctrl+Enter (Ready), `[` `]` (rotate), arrows where they work today.
- No real photos or faces in fixtures or screenshots (CLAUDE.md hard rules).
- Nothing is lost silently: a failed autosave shows its error at the field; an invalid date blocks leaving the photo.
- Quick checks per task: `cd apps/web && bun run lint && bun run typecheck && bun test`; API tasks also `uv run ruff check . && uv run mypy && uv run pytest -q apps/api/tests/test_geo.py`.

## Review Focus

1. Autosave racing navigation: user types a date, then presses › at once → the date is saved on the photo it was typed on, never on the next one (test in Task 4).
2. Batch Undo with differing old values: three photos with three different places, one batch write, Undo → each gets its own old place back (test in Task 4).
3. Ready on the last photo of the queue → empty state shows, no crash, filmstrip empty (test in Task 2).
4. Map click with no pack installed and online search off → the point is saved with the coordinate name and no network request is made (test in Task 4).
5. Touch on the compare handle area vs elsewhere on the photo: a drag that starts away from the handle does not move the divider (test in Task 3).

---

### Task 1 (t01): mockups

Done in the brainstorm: layout A + phone layout + place picker chosen and approved (design.md). No code.

### Task 2 (t02): Review shell, tabs, filmstrip, multi-select

**Files:**
- Modify: `apps/web/src/app/[locale]/(app)/review/page.tsx` (becomes the shell)
- Create: `apps/web/src/components/editor-tabs.tsx` (ARIA tablist + panels)
- Create: `apps/web/src/components/filmstrip.tsx` (strip, selection)
- Create: `apps/web/src/lib/selection.ts` (pure selection logic)
- Modify: `apps/web/src/app/globals.css` (editor grid, breakpoint, padding)
- Modify: `apps/web/messages/en.json`, `tr.json`
- Test: `apps/web/src/lib/selection.test.ts`

**Interfaces:**
- Produces: `type TabId = 'colour' | 'dust' | 'details' | 'faces' | 'crop'`; `EditorTabs({active, onChange, disabled, children}: {active: TabId; onChange: (t: TabId) => void; disabled?: TabId[]; children: Record<TabId, React.ReactNode>})`.
- Produces: `Filmstrip({items, current, selected, onOpen, onSelect}: {items: {id: string; thumb: string}[]; current: string; selected: string[]; onOpen: (id: string) => void; onSelect: (ids: string[]) => void})`.
- Produces (`selection.ts`): `nextSelection(prev: string[], ids: string[], clicked: string, mods: {shift: boolean; ctrl: boolean}, anchor: string | null): string[]`.
- Produces: the shell exposes `beforeLeave(): Promise<boolean>` to children through context (`EditorContext`), which Task 4's autosave registers into; navigation (arrows, filmstrip, Ready, tab change) awaits it.

- [ ] **Step 1: tests for `nextSelection`**: plain click → `[clicked]`; ctrl toggles one id in/out; shift selects the range from `anchor` to `clicked` in `ids` order; shift with no anchor → `[clicked]`.
- [ ] **Step 2: run, see them fail**: `cd apps/web && bun test src/lib/selection.test.ts` → FAIL (module not found).
- [ ] **Step 3: implement `selection.ts`**, then the shell: desktop grid (photo | panel 280–320 px; filmstrip row below), phone (photo sticky top ~45vh, tab strip, panel, bottom bar `‹ Ready ✓ ›`). Tabs: Colour (preset/strength/keep tone/Advanced, today's components), Dust (today's controls; brush still takes over the photo area), Details (today's `MetadataPanel` + `AlbumMove`, rebuilt in Task 4), Faces (today's face panel), Crop/Rotate (±90°, "Edit split" link). Review/Ready toggle moves to the top bar. Orientation-unsure and duplicate chips go on the photo overlay, top left. Multi-select: photo area shows a thumbnail grid of the selection; only Details and Ready are enabled, other tabs disabled with the hint string `review.oneAtATime`. Phone enters multi-select with a "Select" button on the strip. Remember the last tab within the session (start on Colour).
- [ ] **Step 4: test for Review Focus 3** (`selection.test.ts` or a small pure helper for "next photo after Ready"): Ready on the last item → `null` next, and the page renders the existing empty state.
- [ ] **Step 5: run quick checks** (Global Constraints) → all pass.
- [ ] **Step 6: report** (no git: the main loop commits).

### Task 3 (t03): photo overlays: loupe lens, compare handle, delayed spinner, face undo

**Files:**
- Modify: `apps/web/src/components/compare.tsx`, `apps/web/src/lib/zoom.ts`, `apps/web/src/components/face-editor.tsx`, the shell's photo area
- Create: `apps/web/src/lib/drag.ts` (pure handle-drag math), `apps/web/src/lib/history.ts` (undo stack)
- Remove: the "Rendered photo is updating…" status line (and its strings if unused)
- Test: `apps/web/src/lib/drag.test.ts`, `apps/web/src/lib/history.test.ts`

**Interfaces:**
- Produces (`drag.ts`): `dividerAfterDrag(start: number, startX: number, x: number, width: number): number` (0–1, clamped) and `hitsHandle(divider: number, x: number, width: number, slopPx: number): boolean`.
- Produces (`history.ts`): `createHistory<T>(limit: number)` returning `{push(v: T): void; undo(): T | undefined; canUndo(): boolean; clear(): void}`.

- [ ] **Step 1: tests**: `dividerAfterDrag(0.4, 100, 150, 500) === 0.5`; clamps to `[0, 1]`; `hitsHandle(0.5, 260, 500, 24) === true`, `hitsHandle(0.5, 100, 500, 24) === false` (Review Focus 5); history: push 3, undo returns them newest first, `canUndo()` false when empty, limit drops the oldest.
- [ ] **Step 2: run, see them fail.**
- [ ] **Step 3: implement.** Compare: the divider moves only by dragging the handle (pointer events, touch included), from where it is; keyboard arrows on the handle still work. Loupe: a circular lens that follows the mouse or finger over the photo (pointer move with capture on touch), magnifying the point under it; no separate view elsewhere. Spinner: a small overlay in a photo corner shown only if a render is still pending after 300 ms; nothing in the layout moves. Faces: every box move/resize pushes the previous box to a `createHistory` stack (limit 20); an Undo button in the Faces tab and Ctrl+Z while focus is in the Faces tab or on the photo in face mode, never inside a text input.
- [ ] **Step 4: run quick checks** → pass.
- [ ] **Step 5: report.**

### Task 4 (t04): nearest place, integrated place picker, autosave with Undo

**Files:**
- Modify: `apps/api/src/immascan_api/geo.py` (endpoint + Nominatim reverse)
- Maybe create: `apps/api/src/immascan_api/migrations/versions/0009_geo_names_coords.py` (only if the bounding-box lookup needs an index; see Step 3)
- Test: `apps/api/tests/test_geo.py`
- Create: `apps/web/src/components/place-picker.tsx` (replaces `place-field.tsx` + `map-picker.tsx` in Review; keep those files only if another screen still uses them)
- Modify: `apps/web/src/components/metadata-panel.tsx` (autosave, Undo, batch), `apps/web/src/lib/meta.ts`, `apps/web/src/components/map-view.tsx` (result markers, `onPick`)
- Create: `apps/web/src/lib/undo-meta.ts` (pure snapshot/revert logic)
- Test: `apps/web/src/lib/undo-meta.test.ts`

**Interfaces:**
- Produces (API): `GET /api/places/nearest?lat=<float -90..90>&lon=<float -180..180>&online=<bool, default false>` → `Nearest {item: Candidate | None; source: "local" | "nominatim" | None; offer_pack: str | None}` (`Candidate` as in `geo.py`). 422 on out-of-range coordinates. `offer_pack` is the country code pack (one of `COUNTRIES`) to suggest when the answer came from Nominatim or from nothing and that pack is not installed.
- Produces (web `undo-meta.ts`): `snapshot(photos: PhotoMeta[], field: keyof MetaPatch): Record<string, MetaPatch>` and `revertPatches(snap: Record<string, MetaPatch>): {id: string; patch: MetaPatch}[]`.
- Consumes: `beforeLeave` registration from Task 2's `EditorContext`.

- [ ] **Step 1: API tests** (`test_geo.py`): with a fixture pack containing two places 3 km and 40 km from the point → nearest returns the 3 km one, `source == "local"`, `offer_pack is None`; with no pack and `online=false` → `item is None`, `source is None`, no outbound call made (monkeypatch `outbound.stream` to fail the test if called) (Review Focus 4); with no pack, `online=true` and a fake Nominatim `/reverse` answer `{"display_name": "Kadıköy, İstanbul, Türkiye", "lat": "40.99", "lon": "29.03", "address": {"country_code": "tr"}}` → `source == "nominatim"`, `offer_pack == "TR"`; online enabled in settings is required (same rule as `geocode`); out-of-range lat → 422.
- [ ] **Step 2: run, see them fail**: `uv run pytest -q apps/api/tests/test_geo.py -k nearest` → FAIL.
- [ ] **Step 3: implement `nearest`.** Radius 25 km (state it in the docstring). `geo_names` is an FTS5 table, so a lat/lon range on it scans every row: measure on the cities500 + one country pack size; if a lookup takes more than ~50 ms on this machine, add migration 0009 with a plain indexed side table (`geonameid, pack, lat, lon`) filled at pack import and cleared at pack delete, and query that with a bounding box first. Distance: equirectangular approximation is enough at 25 km. Nominatim reverse goes through `outbound.stream` with the same 1 req/s lock, User-Agent and cache as `search_nominatim` (`/reverse?lat=&lon=&format=jsonv2&zoom=14`).
- [ ] **Step 4: web tests** (`undo-meta.test.ts`): three photos with places A, B, C; `snapshot(..., 'place')` then `revertPatches` → `[{id1, {place: A}}, {id2, {place: B}}, {id3, {place: C}}]` (Review Focus 2); a photo with no place reverts to `{place: null}`.
- [ ] **Step 5: implement the picker and autosave.** One panel: search field, result list (favourites first, offline results; "Search online" button as today), and the map showing the results as markers; arrow keys move through the list and pan the map; Enter or click picks; a map click calls `/api/places/nearest` (`online` follows the Nominatim setting) and picks its answer, or the coordinate name if none; when `offer_pack` is set, show "Download <country> places for offline use" which starts `POST /api/geo/packs/{pack}`. A pick saves at once and shows "Saved · Undo". Date and description save on blur; an invalid date stays with its error and blocks `beforeLeave`. Autosave writes go to the photo the value was typed on (capture the id at edit time) (Review Focus 1: a pure test that the patch target is the captured id). Batch: the same panel writes to all selected photos; Undo uses `snapshot`/`revertPatches`. Drag pin and lat/lon fields stay.
- [ ] **Step 6: run quick checks + API checks** → pass.
- [ ] **Step 7: report.**

### Task 5 (t05): visual pass

**Files:**
- Modify: `apps/web/e2e/shots.spec.ts`, `apps/web/e2e/screens.spec.ts` (new selectors, tabs)
- Modify: `README.md` (Review section, if it describes the old layout), `apps/web/CLAUDE.md` if structure notes changed

- [ ] **Step 1:** update e2e specs for the new structure (tabs by role, filmstrip, autosave instead of Save).
- [ ] **Step 2:** the main loop runs Playwright + axe at 390 and 1440 px, light and dark, EN and TR, on a separate compose project (not `immascan-dev`), and fixes or reports every axe violation and horizontal overflow.
- [ ] **Step 3: report.**
