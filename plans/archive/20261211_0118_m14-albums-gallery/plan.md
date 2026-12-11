# m14-albums-gallery — plan

Scope: BACKLOG m14 t01-t06 as refined by the brief's user decisions (binding). Build order
t01, t02, t03, t04, t05, t06; one commit per task. This file is the spec of record.

## Data (migration 0007)

- New table `albums`: `id` (UUIDv7), `name` (1..80), `presets` JSON nullable, the album's bulk
  date (`date_kind` default `none` with the same CHECK as photos, `date_from`, `date_to`,
  `date_text`) and place (`place_name`, `lat`, `lon`, `place_id` FK places SET NULL),
  `created_at`.
- `scans.album_id` FK albums SET NULL, nullable: the album a scan or import was made for.
- `photos.album_id` FK albums SET NULL, nullable, indexed; `photos.date_from_album`,
  `photos.place_from_album` booleans (default false): the field's value came from the album.
- `photo_faces.auto_person_id` FK people SET NULL, nullable: an unconfirmed automatic tag (t05);
  `photo_faces.rejected` JSON list of person ids the user said the face is not (r1).
- Downgrade drops them (batch mode for the FK columns).

The built-in **Default** album is virtual: `album_id IS NULL`. It has no row, so it cannot be
deleted or renamed, has no presets and no bulk values, and always uses the global settings.
The API names it `"default"` (UUIDv7 ids never collide); its label comes from i18n (EN/TR), not
from a stored string. Deleting an album re-homes its photos and scans in Default (SET NULL).

## t01 Albums with presets

API (`albums.py`, router `/api/albums`):
- `GET /api/albums` → `[{id, name, builtin, presets, date, place, photos}]`, Default first
  (`name: null`, `builtin: true`, empty presets), then by name. `photos` = count.
- `POST /api/albums` `{name, presets?, date?, place?}` → 201.
- `PATCH /api/albums/{id}` `{name?, presets?, date?, place?}` (`place: null` clears); Default →
  409 `album_builtin`; unknown → 404 `album_not_found`.
- `DELETE /api/albums/{id}` → 204; Default → 409. Photos and scans go to Default; values that
  came from the album are kept as the photo's own (flags cleared): no metadata is lost.
- Presets `{scanner_id, dpi (50..9600), mode, auto_colour, auto_split}`, each null = not set
  (falls through). Checked by shape; `scanner_id` must exist when saved (422
  `scanner_not_found`); a scanner removed later is ignored by the Scan page.

Scanning and import:
- `POST /api/scans` and `POST /api/imports?album_id=` take an optional `album_id` (`"default"`
  or absent = Default; unknown → 422 `album_not_found`). It travels in the job payload; the job
  stores it on the scan row only if the album still exists then (deleted meanwhile → Default,
  never a failed insert).
- `split.apply_rects`: new photos take `scan.album_id` and get the album's bulk values (t02).
  Re-cut photos keep their album.

Precedence (per-scan override > album preset > scanner preset > global), resolved in the
browser as today (`lib/scan.ts`, tested): scanner = picked > album's scanner > last used >
first; dpi/mode = first of album preset, scanner preset that the device offers, else the 600
dpi rule / colour; auto colour = album ?? scanner ?? follow setting (the per-scan select starts
there and is what is sent); auto split = album ?? global setting, resolved from the job's
`album_id` payload so resumed scans follow their own album.

UI: Scan page gets an Album section on top (select: Default + albums; "New album" name +
Create, which selects it; link to Albums). Changing album resets per-scan choices. New page
`/albums`: create form, Default card (count, "uses the global settings"), one card per album
with name, presets (scanner, dpi, mode, auto colour, auto split), bulk date and place, Save,
Delete (confirm). Nav gains Gallery and Albums.

## t02 Album bulk date and place

One routine `photo_meta.album_fill(photo, album | None)`, per field (date, place):
- if the photo's value came from an album, or the field is empty: take the album's value
  (flag on); if the album has none, clear a value that came from an album (flag off);
- a value entered on the photo (flag off, field set) is never touched.

Called from: new photos in `split.apply_rects`; album date/place change (every photo of the
album except exported ones; ready photos follow, which restarts their version-prune clock
via `updated_at`); move (t03). `photo_meta.apply` clears a field's flag whenever that field is
written by single or batch PATCH, so a photo-entered value wins. A user who clears an
album-sourced value gets an empty field; the next album change or move may fill it again
(empty fields are fillable by rule).

## t03 Move unfinished photos

`POST /api/albums/{id}/photos` `{ids}` (`id` may be `default`) → moved photos (PhotoOut list).
All or nothing like batch PATCH: an unknown id → 404 `photo_not_found`; any ready/exported
photo → 409 `photo_finished`, nothing moves. Each photo: `album_id` set, `album_fill` with the
new album (old album values swapped or cleared; photo-entered values stay). No render, face or
embedding job is queued. `PhotoOut` gains `album_id` (`"default"` for Default),
`date_from_album`, `place_from_album`.

UI (Review, review view only): an album select + Move for the current photo in the side panel,
and for the ticked photos in the batch section. Ready photos are finished: no move control.

## t04 Gallery

API: `GET /api/photos` takes repeatable `status` and `album` (`default` = Default).

`/gallery`: album filter (All, Default, albums); grid of ready and exported photos (first 200,
same shortcut as Review), each the saved version (`variant=preview`, i.e. the current render)
with a status chip; click opens a large view (dialog, preview image, Escape closes). Under
each: **Back to edit** — PATCH `status: review` (metadata untouched) then Review opens on that
photo via `/review?photo=<id>` (Review reads the param like Split reads `scan`).

Exported photos: the API keeps "never out of exported" (`photo_exported`, m-ruling; an export
hash already exists, so a re-edit would flag itself as a duplicate and be sent twice). Their
Back to edit button shows disabled with "Exported" visible. Deviation from "under each"
working for every finished photo; reported for the maintainer.

## t05 Face auto-tagging

Storage: the guess lives on the box (`photo_faces.auto_person_id`), never on the sample, so
every existing reader of `face_samples.person_id` (suggestions, `_reclaim`, `drop_boxes`,
`delete_face`, people counts and samples, `_erase`) keeps treating it as unnamed: it is never a
recognition sample, and cleanup or re-cut deletes it like any unnamed sample.

- Matching moves to `faces.py` (`rank`, `matches(db, sample_id)`): people by best sample among
  named samples of the active model; `people.suggestions` uses it (`people.rank` stays as an
  import).
- `detect_photo` auto-tags the faces it just added when the setting is on: best match ≥ bar,
  at most one face per person per photo (best score wins; people already named or guessed on
  the photo are skipped). Many faces may still share one name (different photos, two people
  with one name): nothing assumes unique names.
- Setting `auto_tag` `{enabled (default true), margin}`: the bar is `threshold(model) +
  margin`, margin default `LIKELY_MARGIN` (the current "likely" bar). Stored as a margin so a
  saved choice keeps its meaning after an embedder switch. `GET/PUT /api/settings/auto_tag`
  `{enabled, bar}` plus read-only `default_bar`, `min_bar` (= the model threshold; a lower bar
  could never fire) → 422 `invalid_auto_tag_bar` outside `[min_bar, 1]`.
- r1 ruling: when a person gains a named sample (PATCH face `person_id`, confirm, PATCH sample
  `person_id`), queue `auto_tag_person` `{person_id}`: over unnamed, unguessed faces of
  unfinished (processing/review/ready) photos, one (faces x named samples) product of stored
  vectors; a face whose best match is this person at or above the bar is guessed, one face per
  photo, none where the person is already named or guessed. "Not this person" (PATCH
  `person_id: null` on a guessed face) appends the person to `photo_faces.rejected` (migration
  0007); neither path ever guesses a rejected pair again. Existing boxes keep it through "Find
  faces again" (that only adds boxes).
- `FaceOut.auto_person_id`. Any PATCH that sets `person_id` or `confirmed`, or DELETE, ends the
  guess; confirm = `PATCH {person_id: auto_person_id}` (existing path: confirmed, stage).
- Export writes auto tags as names (the user saw them in Review before Ready); `strip_faces`
  still removes all. Recorded in DECISIONS.

UI: face list, tags on the photo and the panel show `Name · auto`; the panel shows the guess
with one-click Confirm; the person select changes it. Suggestions are hidden while a guess is
shown. Settings › General: "Tag faces automatically" + bar in percent with the default noted.

## t06 Desktop visual pass

Playwright screenshots (1440x900, EN and TR) of Scan (album section), Albums, Gallery (+ large
view), Review (move control, auto tag), Settings › General; look at each, fix what is off.
PNGs stay in the scratchpad. `/en/albums/` and `/en/gallery/` join `screens.spec.ts` (axe).

## Tests

- API: `test_albums.py` (CRUD, Default refusals, preset validation, scan/import album id and a
  deleted album, split fill, album change fill/replace/clear/keep, PATCH clears flags, move swap
  and 409 all-or-nothing with no jobs queued, delete keeps values, list filters);
  `test_faces.py` auto-tag with synthetic embeddings (bar, one per person per photo, auto never
  a sample, same-name people, cleanup drops it, confirm, export names, settings validation);
  `test_schema.py` table list (model/migration parity already tested).
- Web: `scan.test.ts` precedence helpers; i18n key parity (existing test).
- Gate (root CLAUDE.md) at the end, plus build + `flow.spec.ts` + `screens.spec.ts`.
