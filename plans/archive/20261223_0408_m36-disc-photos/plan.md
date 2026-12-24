# m36 Disc Photos Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development with the
> `feature-workflow` briefs. Read this file, the design's amendments and your task; nothing else is assumed.

**Goal:** Take the photos of a read disc into ImmaScan in one click, each exact copy once, and send them out as
the files they were: same picture bytes, plus the album's dates, places and people.

**Architecture:** A disc photo is a `photos` row without a scan, with a 1:1 row in `photo_originals`. The file
from the disc is the master and is never rewritten. While its look is untouched there is no render file: preview,
faces and duplicates work from the original, and the export tags a copy of it. One job per disc hashes the files,
one imports them; both work in slices and go back to the queue in between.

**Spec:** `plans/archive/20261222_2243_m35-optical-ripper/design.md` (amendments win). Mock-up: `mock-disc.html`,
state 4.

**Estimate:** 11 tasks. m35 took about 4.5 h for 8 tasks, reviews and release included, so expect 4-6 h.

## Global Constraints

- Migration **0018** is m36's; m34 has none. m37 takes 0019.
- Everything on a disc is untrusted: check magic, then header size, then decode. Names from a disc are never paths.
- No full-resolution photo as a NumPy float array. One decode at a time. EXIF is read in batches.
- At most one commit per photo in a job, none in a GET. No route holds the write lock while a file is decoded.
- `photos.master_path` is only opened with `imaging.open_master`. exiftool runs as a subprocess only.
- API returns codes; EN source strings with TR; fixtures are generated, with a `SOURCES.md` line.
- Shared with m37 (starts after m36): `jobs.py`, `disc_files.KINDS`, `transports.MIME`, `PhotoOut`, `carve.rs`.
  Shared with m38 (runs beside m36): `apps/ripper`. m36 touches only `core/src/{carve,index,lib}.rs` and
  `core/tests/`; m38 must leave those alone.

## What the user sees

**Disc page**, new section "Photos" between the reading section and "Files" (follows `mock-disc.html` state 4):

| State | Content |
|---|---|
| checking | "Checking which photos are already in ImmaScan… {n} of {total}" |
| to import | "{new} photos will be imported. {known} are already in ImmaScan and will be skipped." Chips: whole, partly recovered, found without a file name. Album select: "{label} (new album)" (preset), Default, the others. Primary **Accept all (EXIF date and place)**, second **Review one by one**. Hint below. |
| deleted before | "{n} photos you deleted before will be skipped." with a checkbox "Import them too" |
| importing | progress bar, "{done} of {total}", **Stop** |
| done | "{added} photos imported." and, each only when > 0: "{held} wait in Review because the camera's date looks wrong." (link), "{sideways} may be sideways." (link), "{completed} partly recovered photos were completed.", "{failed} could not be opened; you can still download them below." |
| finished | "Every photo of this disc has been exported. You can delete the disc to free {size}." |

Hint: "Accept all takes date, place and camera from the files and marks the photos Ready. You can correct faces
and people afterwards. The pictures are not changed."

**Disc list:** above the history, "{discs} discs hold {photos} photos that are not imported yet" with **Accept all**
(a new album per disc), and "{n} finished discs take {size}" with **Delete them** (house `useConfirm`; the text
names the discs and says that other files on them go too).

**Files table:** condition "found" for carved files; "could not be opened" for a photo that failed to import.

**Review:** `?disc=<id>` shows one disc's photos, `&unsure=1` only those that may be sideways. For a disc photo:
- A box like the printed-text hint (`metadata-panel.tsx:403`): "From the camera: 14 Aug 2004, 15:22 · Canon
  PowerShot A70" with **Apply** and **Dismiss**. If doubtful, it adds "The camera's clock may have been wrong."
  Without EXIF it offers the file's own date ("File date on the disc: …"). With several photos selected: "Apply to
  {n} photos".
- The crop tab has no "Edit split" link. A partly recovered photo has the chip "Partly recovered".

**Albums:** preset "Correct the colours of disc photos" (Off by default / On), help "A corrected photo is saved as
a new JPEG instead of the original file."

**Export:** album select above the list; the list shows the first 200 with "Show all {n}". Note when disc photos
are picked: "Photos from discs are sent as their original files; format and quality apply only to those you changed."

Turkish for the main strings:

| EN | TR |
|---|---|
| Accept all (EXIF date and place) | Hepsini kabul et (EXIF tarihi ve yeri) |
| Review one by one | Tek tek incele |
| {n} are already in ImmaScan and will be skipped | {n} fotoğraf zaten ImmaScan'de, atlanacak |
| The camera's clock may have been wrong | Kameranın saati yanlış olabilir |
| Partly recovered / found without a file name | Kısmen kurtarıldı / dosya adı olmadan bulundu |
| {n} photos you deleted before will be skipped | Daha önce sildiğiniz {n} fotoğraf atlanacak |

**The common case, 20 overlapping backup discs:** insert and Read (1 click per disc, m35), then Accept all on the
list (1), album "All" and Export (2-3), Delete finished discs (2). About 26 clicks in total. A photo that is on
every disc is imported once, into the album of the first disc that had it.

## Review Focus (the tests must pin these)

1. **Orientation applied twice or never.** One EXIF-6 fixture and one mirrored (5) fixture go through preview,
   colour render, face boxes, original export and corrected export; each result shows the red corner top left (t04, t06, t07).
2. **One bad file stops the disc.** The process is killed while decoding file k: the next run marks k as `crashed`,
   goes on with the rest and does not loop; a normal end, a Stop or a slice end marks nothing (t05, t06).
3. **A photo lost between disc and target.** Deleting a disc keeps the imported files; a retry never replaces the
   bytes of an exported photo or of one with an open export; the old file goes only after the commit (t05, t08).
4. **The original's own data damaged by the export.** The compressed picture data is byte-identical, 15:22:31 stays
   15:22:31, existing keywords stay, a changed or dismissed date leaves no old date tag behind (t07).
5. **5,000 photos make 5,000 jobs or renders.** After an import and an app restart no `photo_render`, `photo_faces`
   or `photo_ocr` job exists; a scan queued during the import starts after the current slice (t01, t05, t06).

## Measurements behind the rulings (x86, `VIPS_CONCURRENCY=1`; a Pi is several times slower, not measured)

| What | Result |
|---|---|
| Preview of a 198 MP JPEG | baseline +28 MB, **progressive +593 MB** |
| 29 KB file claiming 14000x14000 | baseline +17 MB, **progressive +578 MB**; interlaced PNG +618 MB, plain PNG +79 MB, one-strip TIFF +80 MB |
| `interlaced` in the header | set by libvips for both formats before any decoding |
| 24 MP EXIF-6 at full size, with colour steps and encode | baseline +108 MB, progressive +175 MB |
| 24 MP EXIF-6 decoded at 1/2 (long side ≤ 4096) | baseline +30 MB, progressive +98 MB |
| 64 MP progressive | preview +229 MB, at 1/4 +215 MB, full with colour +263 MB |
| Cut, zeroed or trailing-junk JPEG | all give a preview with the default `fail_on`; CMYK opens (3.1 s) |
| `autorot()` on a sequential image | fails, "out of order read": EXIF-turned files need random access |
| exiftool reading | 3.7 ms a file for 500 in one call, 143 ms alone |
| exiftool writing | cut and zeroed JPEGs work, picture data identical (10 of 10 files); a broken APP1 is refused, `-all= -tagsfromfile @ -all:all -unsafe` repairs it |
| `-json+=` together with `-json=` | the new keywords were not added: merge keyword lists in Python |
| Preview / SHA-256 / `imaging.orient` v1 | 144 / 8 / 169 ms per 8 MP photo |
| `find_duplicate` with 5,000 photos | 90 ms a photo |
| Room for a job on a Pi Zero 2 W | about 160 MB (m34 t01 report) |
| Counting copies | 15 ms for one 5,000-photo disc, 390 ms for 20: the list must not poll it |
| `photos.scan_id` made nullable by batch migration, 5,000 rows | 0.3 s; a face row and a sample link survived, `foreign_key_check` clean |
| cv2 on BMP and GIF | opens both, refuses a lying header; returns only the first frame of an animated GIF |

Immich (`metadata.service.ts`, main, read 2026-12-23) turns face regions by the file's Orientation, so regions and
`AppliedToDimensions` belong in **stored** pixels. It also falls back to CreateDate and GPS time, so removing a
date means removing all of them.

## Shared contracts

### Database (migration `0018_disc_photos`)

- `photos.scan_id`: nullable (batch, as in 0014). NULL means a disc photo. `rect` = the whole upright picture, angle 0.
- `photo_originals`: `photo_id` PK, FK photos CASCADE · `disc_id` FK discs **SET NULL** · `path` as on the disc ·
  `sha256` of the bytes taken from the disc, indexed, not unique · `size` · `format` jpeg|png|tiff (of the master; no CHECK, m37 adds video formats) ·
  `source_path` null (kept BMP/GIF) · `width`, `height` stored pixels · `orientation` 1-8 · `taken_at` null, local
  `YYYY-MM-DDTHH:MM:SS` · `file_date` null, `YYYY-MM-DD` · `camera` null · `lat`, `lon` null · `doubtful` bool ·
  `hint_open` bool · `carved` bool · `bad` JSON · `damaged_bytes` · `analysed` int.
- `known_files`: `sha256` PK · `why` 'exported'|'deleted' · `at`. Holds hashes only; survives cleanup and disc deletion.
- `disc_files`: + `sha256` null, + `import_error` null, + `carved` bool; index `(disc_id, sha256)`.
- `discs`: + `import_state` JSON null (the `import` object below).

`import_error`: `trying` (being decoded now), `crashed`, `unreadable`, `too_large`, `animated`.
`photo_originals.analysed` (CHECK 0-15): 0 waiting, 1 being worked on, 2 done, 3 crashed; + 4 its faces were looked for
before, so another look leaves them alone; + 8 a run died on it once.
Album preset (JSON in `albums.presets`): `disc_colour: bool | None`, None = off.

### Files

```
data/photos/<id>/original-<first 12 of sha256>.<jpg|png|tif>   master_path; never rewritten
data/photos/<id>/source.<bmp|gif>                              only for converted files, until cleanup
data/photos/<id>/preview.jpg                                   1600 px, Q82, upright by EXIF, sRGB, no tags
data/discs/<disc>/import/                                      work folder, emptied at the start of each slice
```

### Orientation invariant

`imaging.open_master(path: Path, access="sequential", long_side: int | None = None) -> Image` replaces `open_image` for
every `master_path`. A file named `original-*` comes back upright by its EXIF (mirrored ones too), in sRGB by its ICC
profile, without the orientation tag; anything else as today. A file that needs a turn is always opened with random
access, whatever `access` says. `long_side` lets a JPEG decode at 1/2, 1/4 or 1/8 (never below that size) and shrinks
other formats while reading; callers that do not need every pixel pass it.

`photos.rotation` is the turn **the user adds on top**, 0 at import.
Exported tag = `metadata.compose(orientation, rotation)`; clockwise steps 1→6→3→8→1 and 2→7→4→5→2 (checked for all 32
combinations against libvips).

### "Untouched"

`restore.untouched(photo) -> bool` (t01): has an original, colour decided and off, no approved dust. Then `render_path` stays
NULL and `PhotoOut.rendered` is true. Import sets `colour={"enabled": false}`, `dust=None`, `printed_pending=False`
whatever the global settings say, except `colour=None` (the render job decides) when the album preset is on.

### Jobs

`jobs.Again(Exception)`: a handler raises it to give the worker back. The row returns to `queued` and keeps its
progress (only a retry, a crash or a restart sets it to 0). `_claim` orders by `kind in LOW`, `started_at` (NULL first), `id`
and sets `started_at` anew, so fresh jobs go first and sliced ones take turns. A job re-queued after a crash or restart is
fresh again (`started_at` NULL, progress 0). `jobs.SLICE_SECONDS = 20`. `jobs.ON_RETRY: dict[str, hook(db, payload)]`, run by `POST /jobs/{id}/retry`.

| Kind | Payload | Work |
|---|---|---|
| `disc_hash` | disc_id | hash photo files, complete partial photos; queued by a finished `disc_index` |
| `disc_import` | disc_id | import; state in `discs.import_state` |
| `photo_analyse` (LOW) | {} | hashes, embedding, duplicate, faces, sideways check for `analysed = 0`, and the render when the album corrects colours; at most one queued |

### API

`GET /api/discs/{id}/photos` →
```json
{"checking": false, "checked": 1284, "total": 1284, "new": 972, "new_bytes": 900000000, "known": 300,
 "deleted": 12, "lost": 0, "failed": 0, "new_partly": 50, "new_carved": 28, "finished": false,
 "import": {"job_id": "…", "status": "running|done|stopped|failed", "accept": true, "album_id": "…", "total": 972,
            "added": 940, "copies": 0, "completed": 0, "held": 32, "sideways": 41, "failed": 0, "error": null}}
```
`new`, `known` and `deleted` count distinct hashes. `lost` = nothing recovered (never hashed: all-zero files look
alike). `finished` = idle, checked, every photo hash in `known_files`, no video, no photo partly recovered or lost. Files
that could not be opened do not block it; the delete question names their number. `sideways` is counted live.
A row with `too_large` and no hash (`disc_hash` reads ≤ 2 GiB a file, ≤ 4x the image a disc) is checked, in `failed`, not `lost`.

| Route | Body | Codes |
|---|---|---|
| `POST /api/discs/{id}/photos` → 202, as above | `{accept: bool, album_id?: str, new_album?: str 1..80, with_deleted?: bool}` | 404 `disc_not_found`; 409 `disc_busy` (reading, indexing, checking), `disc_importing`, `nothing_to_import`; 422 `album_not_found`; 507 `disk_full` |
| `POST /api/discs/{id}/photos/stop` → 200, as above | – | imported photos stay |
| `GET /api/discs/photos` | – | `{discs: [{id, new, finished, image_bytes}], new}`, `new` distinct over all discs; not polled |
| `POST /api/discs/photos` → 202 | `{accept: bool}` | `{started: [id], skipped: [{id, code}]}` |

- `new_album` with the name of an existing album uses that album. Without either field: Default.
- Both `/discs/photos` routes are registered before `/{disc_id}`.
- `read`, `retry` and `DELETE` of a disc answer 409 `disc_importing` while its import is open. Both sides check under
  `disc_store.lock`, which only works inside the API process (`disc_store.py:31`); the job itself checks the database
  each slice and raises `Again` while an index job of the disc is open.
- Free space needed at the start: 1.3 x `new_bytes` (originals plus previews, an estimate) + `START_FREE`; each file checks `CHUNK_FREE` again.

`PhotoOut`: `scan_id: str | null`; + `original: null | {name, disc_id, format, taken_at, file_date, camera, lat, lon,
doubtful, hint, damaged, carved}`. `GET /api/photos`: + `disc=<id>`, `unsure=true`. `PATCH /api/photos[/{id}]`: +
`original: "apply" | "dismiss"` (photos without an original are left alone; 422 together with `date` or `place`).
`GET /api/exports/candidates?album=`: + `digital: bool`, limit 10,000; `POST /api/exports`: 10,000 ids.
`GET /api/exports/summary?job_id=` → `{queued, running, done, failed, errors: [first 200 failed ExportOut]}`.

### Date and place rules

`doubtful(taken, newest, now)`: before 1995, or 1 January of any year, or January 2000, or more than a day after the
newest file date on the disc or after now. EXIF `0000:…` and unparsable values count as no date.

| | Accept all | Review one by one | Apply |
|---|---|---|---|
| EXIF date, plausible | exact date, Ready | hint | exact date |
| EXIF date, doubtful | hint, **stays in Review** | hint | exact date |
| no EXIF date | no date (album fills), Ready | hint with the file date | file date |
| GPS | place, named by `geo.nearest_local`, else "lat, lon"; never Nominatim | hint | place |

### Export of an untouched disc photo

| Case | Tags |
|---|---|
| photo date = day of `taken_at`; or no date / album date while the hint is open | the file's date tags stay |
| any other date | every date tag removed, then `build_tags`' date (exact: 12:00:00) |
| date cleared or hint dismissed | every date tag removed |
| place | same three rules with all GPS tags |
| rotation ≠ 0 | `IFD0:Orientation` = `compose(…)`, else left alone |
| keywords, subjects | the file's own first, then ours, each once |
| face regions | ours, in stored pixels; "Leave out names" also removes the file's own regions and names |

- "Every date tag": EXIF DateTimeOriginal, CreateDate, SubSec*, OffsetTime*; GPS date and time; IPTC DateCreated and
  TimeCreated; XMP photoshop:DateCreated, xmp:CreateDate, exif:DateTimeOriginal, dc:date.
- Format, quality and "lossless master" do not apply; the extension follows `format`.
- `created_at`: `taken_at` + `+00:00` when the file's date stays, else as today.
- A write that exiftool refuses: rebuild the tag block; if that fails too, send a PNG of the upright picture with the
  tags (lossless, the design's rule for files that cannot hold metadata; a lossy copy is an anti-goal). Warnings do not
  fail an original; reading back `XMP-xmp:CreatorTool` and Orientation decides.
- A corrected disc photo is sent as its render, with the camera's tags carried over (`-tagsfromfile`, without
  Orientation, IFD1, ICC, XMP-tiff and regions), then the table above. "Lossless master" then sends the tagged original.

### Manifest

`Entry` gains `"carved": true`, left out when false. Path `found/found_<sector, 7 digits>.jpg`; `mtime` null.

## Tasks

Line numbers are those of commit affce2e; m34 still edits `faces`, `imaging`, `jobs`, `restore` and `split`, so search by name.

Order: **t01** first; then **t02, t03, t04, t07** in parallel; **t05** (after t03 and t04) and **t06** (after t04) in
parallel; **t08** after t05; **t09** after t05; **t10** after t06, t07 and t09 (shared messages files); **t11** last.
Tasks that run in parallel share no file.

### t01 Schema and job slices
Files: `models.py`, `migrations/versions/0018_disc_photos.py`, `jobs.py`, `restore.py` (`untouched` only), `main.py`;
empty modules `disc_photos.py` and `analyse.py`, imported in `main.py` so their handlers register (the worker imports
`main`); tests `test_schema.py`, `test_jobs.py`.
Produces: the tables, `Photo.original` relationship (`lazy="selectin"`, `passive_deletes`), `untouched`, `jobs.Again`,
`ON_RETRY`, `SLICE_SECONDS`.
- [ ] After 0018 `photos` still has every CHECK, foreign key and index it had, compared by reflection with 0017.
- [ ] Migrating a 0017 database with a scan photo, a face and an export keeps all three; downgrade is not offered.
- [ ] Deleting a photo deletes its original row; deleting a disc sets `disc_id` to NULL.
- [ ] `Again` → `queued`, progress kept, no error, `finished_at` null; also through the zygote (m34).
- [ ] With an `Again` job and a newer fresh job waiting, the fresh one is claimed first; a LOW job still goes last.
- [ ] A lost owner's `Again` changes nothing.

### t02 Carving (Rust; may run beside everything)
Files: create `core/src/carve.rs`; modify `core/src/index.rs`, `lib.rs`, `core/tests/index.rs`.
`carve(disc, claimed: &[Range<u64>], out)` runs after the last session in `index()`, only when no file system was found or
a warning other than `limit_reached` says that something is missing. JPEG only.
- A candidate starts at the start of a good, unclaimed sector with `FF D8 FF`. Segments are walked by their length, then
  entropy data to EOI. Ends at EOI, a claimed sector, the next candidate, the track end or 64 MiB.
- Kept when the frame header says both sides ≥ 200. A missing EOI marks the last two bytes as bad.
- Own budget of one visit per sector; at most 10,000 files, then `limit_reached`.
- [ ] A disc whose directory is destroyed yields its three JPEGs, bytes identical, names by sector.
- [ ] A JPEG with an EXIF thumbnail gives one file; a listed JPEG gives none.
- [ ] A bad sector inside gives one file with that range in `bad`; a missing end gives one partly recovered file.
- [ ] A progressive JPEG (tables and several scans before EOI) is one whole file.
- [ ] A healthy disc with a deleted photo in its free space yields no carved file.
- [ ] Random bytes, a segment length of 0 and `FF D8 FF` in every sector end within the budget.
- [ ] A disc without unclaimed data gives the same manifest as before.
Done: cargo fmt, clippy, test and deny through `scripts/cargo.sh`.

### t03 Hash the photo files
Files: `disc_files.py`; test `test_disc_files.py`.
- `row()` takes `carved` (strict bool); a name that starts with `._` (Mac side file) is kind "other".
- `index_job` deletes and re-inserts all rows on every read, stop and retry (`disc_files.py:213`), so it first keeps `(sha256, import_error)` by (path, extents, bad) and puts them back on equal rows.
- `hash_job`: photo rows without a hash and with something recovered, through `content()`; a commit per 200 files or slice.
- [ ] A re-index of an unchanged disc hashes nothing; a row whose `bad` changed is hashed again and loses its error.
- [ ] Two rows of the same name with other extents keep their own hashes.
- [ ] Fully lost and empty files get no hash.
- [ ] A slice of 0 s: `Again` until done, each file read once; the disc deleted in between ends the job quietly.

### t04 Reading an original (pure functions)
Files: create `originals.py`; modify `imaging.py`; tests `test_originals.py`, fixtures generated in the test.
```python
sniff(head: bytes) -> Literal["jpeg", "png", "tiff", "bmp", "gif"] | None
check(path) -> Format                    # Unusable("unreadable" | "too_large" | "animated"), header only
to_png(path, dst) -> None                # BMP, GIF
make_preview(path, dst) -> tuple[int, int]        # stored width, height
read_tags(paths: list[Path]) -> dict[Path, Tags]  # one exiftool call; a missing answer is empty Tags
doubtful(taken, newest, now) -> bool
completes(whole: Iterator[bytes], partial: Path, bad: Spans) -> bool   # equal outside `bad`
```
- Limits: 128 MP (every photo may be read whole for a render), 64 MP when `interlaced` is set, 50 MP for BMP/GIF. When `lowmem.active()`: 24 MP
  (a render with colours fits 512 MB), progressive JPEG 12 MP, GIF 16 MP. The BMP/GIF magic is
  checked before `cv2.imread`, which picks its decoder by content.
- [ ] CMYK, grey, progressive, 16-bit PNG, multi-page TIFF, cut and zeroed JPEG give an sRGB preview.
- [ ] Interlaced 14000x14000 JPEG and PNG, a 65000x65000 header and a 30000x30000 BMP give `too_large` without a decode.
- [ ] A TIFF named `.bmp` is treated as a TIFF; text named `.jpg` is `unreadable`; an animated GIF is `animated`.
- [ ] PNG from a palette BMP and a GIF: pixels equal.
- [ ] All eight orientations through `open_master`, with default access and with `long_side`: red corner top left, no tag.
- [ ] `doubtful`: 2000-01-01, 2004-01-01, 2000-01-17, 1980 and a date after the disc are; 2004-08-14 is not.
- [ ] Tags of a hostile file (10 MB of comments, bad MakerNotes) come back or are empty; no exception.

### t05 Import job and routes
Files: `disc_photos.py`, `discs.py` (three refusals), `main.py` (router); tests `test_disc_photos.py`. `index_job` (t03)
queues `disc_hash` by name.
- One slice: take up to 50 new hashes in path order; copy to the work folder with fsync; `read_tags` once; per file:
  decode, move, insert. The commit that adds photo k clears its mark and sets `import_error="trying"` on file k+1; the
  first file of a slice gets its own commit; the last commit of a slice and a Stop leave no mark. `Photo.index` counts on
  per disc, for `{seq}`.
- A slice that starts and finds `trying` turns it into `crashed`. `ON_FAIL["disc_import"]` queues the job again if there is
  such a mark (each round drops one file, so it ends). A new POST clears `crashed`: a container update in the middle of a
  decode looks the same, so the user can try those files once more.
- The end queues `photo_analyse`.
- [ ] Accept: Ready, date, place, album; a doubtful one in Review with its hint; not accept: all in Review.
- [ ] Two discs with 3 of 5 photos in common: the second adds 2 and says 3 known; still so after export, cleanup and
      deleting the first disc.
- [ ] A photo listed twice on one disc is imported once.
- [ ] Kill during file 3 of 5, and during the first file of a slice: 4 imported, that file `crashed`, no photo twice, work
      folder empty.
- [ ] Slices of one file, a Stop and a normal end leave neither `trying` nor `crashed`; a new POST tries a `crashed` one.
- [ ] A deleted photo is skipped, and imported `with_deleted`.
- [ ] Every 409, 422 and 507 in the table; read, retry and delete refused during an import.
- [ ] Stop after 2 of 5 keeps 2; a new POST adds 3.
- [ ] Disk full in the middle: `disk_full`, all rows have their files.

### t06 Disc photos inside the app
Files: `restore.py`, `photos.py`, `photo_meta.py`, `faces.py`, `cleanup.py`, `albums.py`, `ocr.py`, `analyse.py`; tests `test_photos.py`, `test_restore.py`, `test_cleanup.py`, new `test_analyse.py`.
- Every reader of `master_path`: `_stats_copy`, `_preview_master`, `photo_dust` use `open_master` with `long_side`, `process`
  at full size (`restore.py:666,745,1203,841`); `retile_master` (`restore.py:1046`) skips originals, a strip TIFF would be
  rewritten in place; `photo_ocr` (`ocr.py:341`) returns for them; `faces.oriented` (`faces.py:131`) takes an untouched
  photo with `long_side=4096`, not the whole `restore.process`. `exports.py:471` is t07's.
- `enqueue_render` and `photo_render` write no file for an untouched photo; the job only refreshes the hashes.
- `queue_missing_renders` (`restore.py:987`) skips untouched photos in both of its conditions (no render, other
  embedding model) and queues one `photo_analyse` instead, after resetting `analysed`.
- `get_image`: untouched `preview` without a user turn is the stored file. `render` is the original itself (JPEG or PNG
  without a user turn; browsers apply the EXIF orientation), exact media type and `nosniff`; else the preview. Nothing
  is decoded at full size in a request, as `get_image` promises today.
- `analyse`: same guard as the import: `analysed=1` is committed first. A run that finds it puts the photo back in the
  queue once (a restart or a power cut must not cost a healthy photo its analysis); the second death on the same photo
  sets 3. `ON_FAIL` queues the job again. Errors before the first photo is marked blame none.
- Another look (lost or stale render, new vector model) never searches for faces: boxes the user drew, moved or named
  stay as they are, and deleted face data does not come back. "Detect faces" on the photo still does. After an
  exchange for better bytes (t08) untouched automatic faces go and the photo is searched like a newly imported one, also
  after "Delete all face data"; if the user drew, moved, named, confirmed or rejected any face, all stay and it is not.
- Face vectors are computed before the write lock is taken; the commit then checks that the photo is unchanged.
- One `Others` object (hash and vector matrices) per slice instead of a table read per photo. Photos of an album with
  `disc_colour` are rendered here too. Sideways check
  with model v1 only for EXIF orientation 1 or none and only 90/270 when sure: sets `orientation_unsure`, never turns.
- Cleanup and delete: `scan_id` NULL is no scan (`cleanup.py:57,171`; `photos.py:233`); delete writes `known_files`.
- [ ] Import and restart with 50 photos, also into an album with `disc_colour`: no `photo_render`, `photo_faces` or
      `photo_ocr` job.
- [ ] Kill while analysing photo 2 of 4: the others are done, photo 2 is tried once more; killed again, it is 3 and is
      not tried at the next start.
- [ ] `retile_master` leaves a strip-TIFF original byte-identical.
- [ ] Colour on → render file; off again → none, `rendered` stays true, spinner never waits.
- [ ] Face boxes of the EXIF-6 fixture lie on the face in the preview, also after a further turn.
- [ ] Global dust, colour and OCR settings on: a disc photo stays untouched; with the album preset it is corrected.
- [ ] Cleanup of an exported disc photo removes its folder and row, keeps `known_files`, and counts no scan.
- [ ] Apply and dismiss, single and batch; a batch with a scan photo passes.
- [ ] `analyse` finds the same duplicates as `find_duplicate` on the fixture set.

### t07 Export
Files: `metadata.py`, `exports.py`, `transports.py`; tests `test_metadata_export.py`, `test_export.py`.
- `metadata.write_original(src, dst, photo, faces, *, version, strip_faces=False)`; `metadata.write(…, carry: Path | None)`;
  `compose()`; `stored_box(box, tag)`. `MIME` gets `.png`. `_send_one` takes the suffix from the file it sends and adds
  the hash to `known_files` after the target confirmed.
- `run_export` sends `queued` and `running` rows for a slice of 60 s, then `Again`; `ON_RETRY["export"]` puts failed
  rows back to `queued`.
- [ ] Every row of the two export tables, read back with exiftool; scan data identical for JPEG.
- [ ] EXIF 6 + a user turn of 90 gives 3; mirrored 5 + 90 gives 2; regions turn back to the face.
- [ ] A broken APP1 is sent as the original; when exiftool refuses twice (patched, no real file was found that libvips
      opens and exiftool cannot repair) a PNG with the tags and equal pixels is sent.
- [ ] BMP: a PNG with date, place and names; the BMP is there until cleanup.
- [ ] Corrected photo: new JPEG with Make, Model and 15:22:31.
- [ ] Folder, SFTP and Immich (stub): right name and MIME; Immich gets `taken_at`.
- [ ] 120 exports over several slices: each sent once; one failure is retried alone.

### t08 More complete bytes
Files: `disc_photos.py`, `originals.py`; tests `test_disc_photos.py`.
- After hashing: a photo of this disc with `damaged_bytes > 0`, not exported, no open export, whose path and first extent
  match a file with fewer damaged bytes → new file, new preview, then one commit that changes `master_path`, hash and
  damage and resets `analysed`; then the old file goes. A touched photo renders again.
- During an import: a file of the same size and base name as a partly recovered photo of **another** disc, equal outside
  its holes (`completes`), replaces it the same way; a partial copy of a whole photo counts in `copies`.
- An exported photo's better file is new on the panel. If the old photo is still here, its date, place, description and
  album are copied.
- [ ] Retry: same photo id, tags, people and album; new bytes; `completed` = 1.
- [ ] Exported or export open: bytes unchanged.
- [ ] Damaged on disc A, whole on disc B: one photo, whole; the other order: one photo, `copies` = 1.
- [ ] Same name and size but another picture: two photos.

### t09 Disc pages (web)
Files: create `components/disc-photos.tsx`; modify `disc-view.tsx`, `disc-files.tsx`, `app/…/discs/page.tsx`,
`lib/discs.ts`, `lib/errors.ts`, `messages/{en,tr}.json`; tests `lib/discs.test.ts`.
- Polls every 2 s only while checking or importing; the list query runs on open and after an action.
- The album select presets an album that already has the disc's name; an unnamed disc uses "Disc {date}".
- [ ] `photosState(summary)` for every row of the state table; album preset; `finished` only with the delete hint.

### t10 Review, Gallery, Albums, Export (web)
Files: `review/page.tsx`, `metadata-panel.tsx`, `lib/meta.ts`, `lib/printed.ts`, `albums/page.tsx`, `lib/albums.ts`,
`export-send.tsx`, `lib/export.ts`, `messages/{en,tr}.json`; tests beside the libs.
- Progress of a send comes from `/exports/summary`, not from every row.
- [ ] `originalOffer(photo)`: camera date, file date, doubtful, none after apply or dismiss.
- [ ] Undo after Apply restores the date and place.
- [ ] A scan photo shows exactly what it showed before.

### t11 End to end, Pi check, docs
Files: `e2e/fake_indexer.py` (its "photos" are 20 KiB of no picture; use generated JPEGs), `e2e/discs.spec.ts`,
`scripts/pi_bench.py`, `docs/DECISIONS.md`, `BACKLOG.md`, README, `CHANGELOG`, component `CLAUDE.md` files.
- [ ] e2e: read → Accept all → Ready → export to a folder → second disc says "already in ImmaScan"; both languages, axe.
- [ ] `pi_bench.py --app` under the m34 memory cap: import 200 photos of 8 MP, one 16 MP progressive, one interlaced
      bomb (`too_large`).
      Same for the analysis of a 24 MP photo with faces. Pass: no OOM kill, web answers throughout. Record seconds per
      photo and peak; lower the 16 MP limit if it fails.
- [ ] 5,000 small photos on this machine: Review, Gallery and Export open; note the times.

## Where the design does not survive, with rulings

1. **"Straight to Ready"** (a decision of the user) for doubtful dates. Nobody looks at them in a bulk accept and a wrong year
   is hard to find later. Ruling: these wait in Review with the hint; all others go to Ready. It is one branch in t05:
   remove it if the user says no.
2. **Automatic deletion of the image** ("kept until import is confirmed, then deleted; map and fingerprint kept"). A12
   deletes the record with the image, and videos wait for m37. Ruling: nothing is deleted by itself; finished discs are
   offered for deletion in two clicks. Cost: up to 4.7 GB a DVD until then; the list shows it.
3. **"found_N"**: a running number changes when a retry finds more. Ruling: the sector number.
4. **Carving "TIFF/RAW headers"**: a TIFF has no end mark, and a RAW's first image is a thumbnail that would be imported
   as the photo. Ruling: JPEG only.
5. **"PCX and similar"**: no decoder in the image reads PCX. Ruling: PCX stays an "other" file to download. An animated
   GIF is not turned into its first frame; it stays a download too.
6. **"with the disc's date"**: a burn date is not the date of a photo. Ruling: carved files get no date but their EXIF.
7. **Existing duplicate search and one job per photo** do not scale to a disc. Ruling: `photo_analyse` in slices.
8. **Carving "unclaimed good ranges"** on a healthy rewritable disc would bring back photos the user deleted, and Accept
   all would import them. Ruling: only when the list is known to be incomplete (the design's own condition).

## Questions for the user (we build on the default)

1. Accept all: photos with a doubtful camera date wait in Review? **Default: yes.**
2. A photo deleted in ImmaScan that is on a later disc: skip it, with a checkbox to import it? **Default: yes.**
3. Photos that look sideways but carry no EXIF turn: mark them, or turn them automatically? The classifier is wrong and
   sure on about 0.5 % (20-25 of 5,000). **Default: mark only.**
4. Names of exported disc photos: ImmaScan's template, or the name on the disc? **Default: the template.**

## Out

- Correcting a whole camera's clock by an offset; turning several photos at once (BACKLOG).
- RAW files as photos, PCX, HEIC; carving PNG, TIFF and videos (videos: m37).
- Recognising a photo that Immich already has from elsewhere: tags change the file's checksum.
- Adding a copy to a second album. A paged Review; `apiAll` keeps its shortcut and gets the disc filter.

## Risks and what cannot be tested here

- Real camera files: only generated EXIF and a fake broken MakerNote were tried. Ask the user for one real disc run.
- Real Pi speed and SD-card wear; the simulation covers memory, not storage. Hours for 5,000 photos are possible.
- Immich was read, not run: check one turned photo with a face on a real server before the release.
- Disk: originals are copied out of the image, so a disc needs its photos' size x 1.3 on top of the image.
- Files changed by another program (a rotated copy, new tags) are not exact copies; they get today's duplicate chip.
- `cv2` parses BMP and GIF from an untrusted disc: a new parser in the attack surface, behind magic and size checks, in
  the job process.
