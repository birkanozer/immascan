# m37 Video Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development with the
> `feature-workflow` briefs. Read this file, `plan-m36.md` (its contracts are used here), the numbers in
> `spike-m37.md` and your task; nothing else is assumed.

**Goal:** Take the videos of a read disc into ImmaScan, show what is in them and who is in them, and send them out
without re-encoding, with date, place, people and description inside the file.

**Architecture:** A video is a `photos` row with `media = 'video'`, a row in m36's `photo_originals` for its file and a
1:1 row in `videos`. Its picture everywhere (Gallery, Review, albums) is one frame, so the existing pages work. One
low-priority job looks through the waiting videos: frames, strip, faces. The export remuxes into MP4 or MOV, checks the
packets, and exiftool writes the tags. ffmpeg only ever runs through one module with fixed limits.

**Spec:** `plans/archive/20261222_2243_m35-optical-ripper/design.md` (amendments win).

## Split: two releases

The whole scope is 19 tasks. Proposed:

| Release | Content | Tasks |
|---|---|---|
| **1: m37-video** | all video files on discs; a DVD title set as one item; poster, strip, metadata, faces, export; damage marked | 13, below |
| **2: Video CD and DVD-VR** (own milestone, after m39) | raw 2352-byte sectors in reader, agent and server; `VR_MOVIE.VRO` split per recording | 6, outline at the end |

Why this cut: release 1 covers camcorder DVDs, DivX, camera clips and AVCHD, needs no new reader, and touches no Rust.
Release 2 changes `drive/linux.rs`, which m38 splits for Windows and m39 for macOS: after them the new command is written
once. Neither disc type of release 2 can be tested here, and we do not know yet whether the user has any (question 1).

**Estimate for release 1:** m35 took about 4.5 h for 8 tasks, reviews and release included, so about 7 h.

Line numbers below are today's (`feature/m34-zero-2w`); m34 and m36 will move them, the names stay.

## Global constraints

- Migration **0019** (0018 is m36's). Starts after m36 is merged.
- A video file is hostile input. ffmpeg and ffprobe run only through `video_tools.run`; the demuxer is always named by
  our own table, never guessed by ffmpeg. No shell, no list files, no names from the disc in arguments.
- Nothing about a video goes through `/tmp`: it is RAM in the compose file (`deploy/compose.yaml:22`,
  `exports.py:447`). Work files live in `data/work/`.
- The original is never changed. It goes only with the photo row (delete, or cleanup after a confirmed export).
- An export is "done" only after the packets were compared, the tags read back, and the target has confirmed.
- Every face sample keeps its crop and `model_id` (hard rule); sampled frames are deleted after use.
- ffmpeg is LGPL in our own build; the image carries its licence text and the source address. Never `--enable-gpl`.
- API returns codes; EN source strings with TR; test clips are generated, with a `SOURCES.md` line.

## What we need from m36 (exact names from `plan-m36.md`)

| From m36 | Used for |
|---|---|
| `photos.scan_id` nullable; `photo_originals`; `Photo.original` | a video's file, hash, dates, place, damage |
| `known_files`; `disc_files.sha256`, `import_error`; `discs.import_state` | skipping known videos, marking bad ones |
| `disc_hash`, `disc_import`, `jobs.Again`, `SLICE_SECONDS`, `ON_RETRY` | videos join the same two jobs |
| no CHECK on `photo_originals.format` | videos store `vob`, `avi`, … there |
| `photo_analyse` | must skip `media = 'video'` (t07 adds the filter) |
| `restore.untouched`, `imaging.open_master`, `preview.jpg` | a video is always untouched, so it never gets a render |
| the hint box (`original: apply/dismiss`), `doubtful`, the date and place rules | used for videos unchanged |
| `metadata` date and place table for untouched files | t08 applies the same rows to video tags |
| `DiscPhotos` panel, `/exports/summary` | extended, not copied |

One change to m36's contract: `finished` says "no video". m37 replaces it by "every video exported or deleted".

## What the user sees

**Disc page, "Photos" section** becomes "Photos and videos":
- "{new} photos and {videos} videos will be imported." Under it a checkbox, on by default: "Also import the {n} videos
  ({size})". While they are copied: "Copying video {n} of {total}…".
- Done: "{n} videos imported. ImmaScan now looks for faces in them; you can go on meanwhile."
- The files table shows a DVD title as one line, "DVD title 1 (4 files)"; the menu files are listed as "DVD menu".
- The "not read yet" note for Video CD tracks stays until release 2.

**Gallery, filmstrip, selection grid, albums:** the poster with a badge "▶ 12:34".

**Review**, for a video:
- The stage shows the poster, under it the strip (10 frames, scrolls sideways). When the browser can play the file
  (H.264 with AAC or MP3 in MP4/MOV), a player takes the poster's place. Otherwise one line: "Your browser cannot play
  this format. **Download the original**".
- Only the Details and Faces tabs. No turn buttons or keys, no compare.
- Details, first line: "DVD video · 720x576 · 1 h 02 min". Notes when true: "Partly recovered: the picture may freeze or skip
  at the damaged places." / "The subtitles are not exported." / "This format cannot hold the details, so they go into a
  separate .xmp file next to the video."
- Faces: "Looking for faces… 40 %", then one card per person found: face, "on screen about 12 min · first at 0:03:12", and
  the same naming controls as for photos. Longest on screen first. Buttons "Look again" and per card "Not a face". No boxes, no drawing.
- With faces switched off: "Faces are not searched in videos (Settings)." and a button "Look for faces in this video".

**Export:** note when videos are picked: "Videos are sent as MP4 or MOV with the same picture and sound data; format and
quality do not apply." If faces are still being searched: "ImmaScan is still looking for faces in {n} videos. People found later
will not be in the files you send now."

**Settings > General**, after "Automatic tagging": "Look for faces in videos", help "On a Raspberry Pi 4 this can take half an hour for each
hour of video." Default: on; off in low-memory mode.

| EN | TR |
|---|---|
| Photos and videos | Fotoğraflar ve videolar |
| Also import the {n} videos ({size}) | {n} videoyu da içe aktar ({size}) |
| DVD title {n} / DVD menu | DVD bölümü {n} / DVD menüsü |
| on screen about {time} · first at {at} | yaklaşık {time} görünüyor · ilk {at} |
| Your browser cannot play this format | Tarayıcınız bu biçimi oynatamıyor |
| Look for faces in videos | Videolarda yüz ara |
| Partly recovered: the picture may freeze or skip at the damaged places | Kısmen kurtarıldı: hasarlı yerlerde görüntü donabilir veya atlayabilir |

## Review Focus (the tests must pin these)

1. **A video leaves incomplete and its original is then cleaned up.** Before tagging, the packet hashes of source and result are
   compared (for H.264 from AVCHD only the number of packets per stream, see `video_tools`); a mismatch, a killed ffmpeg or a full disk fails the export and keeps the original (t03, t08).
2. **Tags vanish without an error.** `build_tags` on an MP4 loses its EXIF tags with exit code 0 (spike). Every tag is read back from
   the finished file; date, place, people and description are each asserted for MP4, MOV and sidecar (t08).
3. **A joined DVD title is seen only up to the first clock restart.** On a title of three recordings the last sampled frame and
   the duration are near its end, and picture and sound stay together (t03, t06b).
4. **A hostile file reaches the network, other files or all memory.** A playlist named `.vob`, an SDP named `.mpg`, a 16000x16000 picture and
   a file that never ends each give an error code within the limits (t03).
5. **A video blocks the app.** A scan queued while frames are read starts after the current slice (the remux is one step and is
   waited for); a crash in the middle goes on
   where it was; a video that kills its process twice is marked failed and the next one runs (t06b).

## Shared contracts

### Rulings from the spike

- **Container:** MP4 when the video is MPEG-1, MPEG-2, MPEG-4 ASP, H.264 or HEVC and every sound track is AC-3, E-AC-3, MP2, MP3 or AAC.
  Otherwise MOV for DV, MJPEG, DivX 3 and H.263 and for all of the first list with PCM sound. Files that already are MP4, MOV, M4V or 3GP are not
  remuxed, only tagged in a copy. Everything else (WMV, unknown) is sent as it is, with a `.xmp` sidecar.
- **Sound that neither holds** (DVD LPCM, ADPCM, 8-bit PCM in MP4): unpacked to PCM, 16 bit or 24 bit by the source. No sample changes.
- `mpeg4_unpack_bframes` is always on for MPEG-4 ASP. **Never `-fflags +genpts`:** on AVI it shifts the picture by up to 0.16 s against the
  sound, and MPEG titles do not need it.
- MPEG-PS and -TS are remuxed to a work file first; duration, slices and frames come from that, never from the original.

### Database (migration `0019_videos`)

- `photos.media`: String, not null, server default `'photo'`, CHECK in ('photo', 'video').
- `videos`: `photo_id` PK, FK photos CASCADE · `container` (our demuxer name) · `video_codec` · `audio_codecs` JSON list ·
  `duration_ms` null until looked through · `width`, `height` stored · `interlaced` bool · `export_as` mp4|mov|original ·
  `subtitles` bool · `scan` waiting|running|done|failed · `scan_faces` bool · `position_ms` int · `tries` int ·
  `scan_error` null.
- `photo_faces`: + `at_ms` null, + `seconds` null. For a video `box` is the box in the frame at `at_ms`.
- `disc_files`: + `item` null: path of the first file of the video this file belongs to; own path for a single video file; NULL for
  photos, other files and DVD menus. Hash and `import_error` of an item sit on its first row.
- Setting `video_faces`: `{"enabled": bool}`; no row = default.
- In `models.py` (t01): class `Video` and the relationship `Photo.video` (None for a photo; like `Photo.original` it is loaded with the
  photo and deleted with it). `scan` starts as `waiting`, `position_ms` and `tries` as 0; `container`, `video_codec`, `audio_codecs`, `width`,
  `height`, `interlaced`, `export_as`, `subtitles` and `scan_faces` must be given. `at_ms` and `seconds` are integers. No downgrade, as for 0018.

For a video, `photo_originals` holds: `source_path` = the video file; `format` = its extension; `width`/`height` as stored, `orientation` 1;
`bad` in the joined file; `analysed` true (m36's job must not take it). `photos.master_path` = `preview.jpg`; `phash` stays NULL, so no
duplicate search and no `ExportHash`.

`import_error` gains `not_video` (a `.dat` that is no video: not counted as failed).

### Files

```
data/photos/<id>/video-<first 12 of sha256>.<ext>   the original; a DVD title's VOBs joined in order, ext vob
data/photos/<id>/preview.jpg                        poster, upright, square pixels, at most 1600 px
data/photos/<id>/strip.jpg                          10 frames side by side, each 160 px high
data/work/<photo_id>/                               work.mp4|mov, frames/, faces.npz; removed when the scan ends
data/work/export-<export id>/                       remux and tagged copy; removed after the send
```

At start `data/work/*` is removed except for videos with `scan = 'running'`.

### `video_tools.py` (the only module that starts ffmpeg or ffprobe)

```python
class VideoError(Exception): ...   # .code: not_video | unreadable | too_large | timeout | no_space | no_memory | changed | unsure
def demuxer(head: bytes, ext: str) -> str | None          # mpeg mpegvideo mpegts avi mov matroska asf dv
def run(tool, args, *, seconds: float, out_bytes: int, cwd: Path) -> str
def probe(path: Path, demuxer: str) -> Probe              # streams, size, aspect, field order, subtitles; no duration for PS/TS
def plan(p: Probe) -> Plan                                # export_as, codec and filter arguments
def remux(src, dst, p: Probe, plan: Plan) -> None         # one pass, second output = streamhash; then compares; VideoError("changed")
def duration_ms(path) -> int                              # of a remuxed or MP4/MOV/AVI/WMV/MKV file
def frames(src, demuxer, start_ms, seconds, dst: Path, codec) -> list[tuple[int, Path]]   # (at_ms, jpeg)
```

- Every call: `-nostdin -v error -protocol_whitelist file,pipe -f <demuxer> -max_pixels 9000000 -threads n` (n = 1 in low-memory mode, else 2),
  own process group, minimal environment, `nice 10`; RLIMIT_AS 1 GiB, RLIMIT_CORE 0, RLIMIT_CPU and wall clock = `seconds`, RLIMIT_FSIZE = `out_bytes`.
  At the timeout the group is killed.
- Limits: probe 60 s; remux and hash 120 s + 1 s per 2 MB; frames 300 s per slice.
- MPEG with a zeroed start is recognised by its extension; probe then with `-probesize 50M -analyzeduration 100M` (103 MB).
- `remux`: `-f <demuxer> -i src -map 0:v:0 -map 0:a? -c copy [-bsf:v …] [-c:a pcm_…] -f mp4|mov dst` and, in the same command, the same maps and
  codecs with `-f streamhash -hash md5 src.hash`; then `streamhash` of `dst`.
- ffmpeg exits with 0 after a read error of the source, and the hashes of that run agree. So `run` fails on "Error during demuxing", and `remux`
  reads the source a second time (ffprobe): the same bytes per stream, else `changed`. More in the source than in the remux (a stream that starts after the first 50 MB, a second
  picture stream, over 256 KB behind the last packet that are no index and no zeros, junk) is `unsure`, no broken video: export the original with a
  sidecar and set `export_as` to `original` (t08). `remux(…, to_look=True)`, for the scan only, keeps what could be read and answers False;
  the scan then sets `export_as` itself.
- `no_memory` (also the system's kill) is never the file's fault: try again. `frames` never gives an empty list: `unreadable`, also past the end.
- Comparing: hash per copied stream; H.264/HEVC from TS by packet count (length fields replace start codes, and turning them back
  does not give the source's bytes: tested); unpacked sound by the hash of
  its samples.
- `frames`: `-ss` before `-i`, `-skip_frame nokey` for MPEG-1/2, H.264 and HEVC, all frames for the rest; filter
  `select='isnan(prev_selected_t)+gte(t-prev_selected_t,1.9)'`, `estdif=mode=frame:deint=interlaced`, square pixels;
  `-fps_mode passthrough -enc_time_base 1:1000 -frame_pts 1`, so the file name is the time in ms. Never `-copyts`.
  Jumping into an original AVI gave only right frames, also with packed B-frames.

### Jobs

| Kind | Payload | Work |
|---|---|---|
| `disc_hash`, `disc_import` (m36) | disc_id, then also `last`, `part` | now also video items, after all photos and with the lowest priority; at least 64 MB of one per slice |
| `video_scan` (last, HEAVY) | {} | next video with `scan = 'waiting'` or `'running'`; at most one queued |

`video_scan`: remux if needed → slices of 120 s of video, `Again` after `SLICE_SECONDS` → finish. `tries` goes up when a slice starts and
back to 0 when it ends; at 2 the video is `failed` with its import poster. `ON_FAIL` queues the job again for the others.

### API

| Route | Body | Answer |
|---|---|---|
| `GET /api/photos/{id}/strip` | – | JPEG; 404 `no_strip` |
| `GET /api/photos/{id}/video` | `?download=true` | the original with Range (Starlette's `FileResponse` does it); 404 `not_a_video` |
| `POST /api/photos/{id}/video/scan` | `{faces: bool}` | 202 job; 409 `video_busy`; 404 `not_a_video` |
| `GET`/`PUT /api/settings/video_faces` | `{enabled}` | `{enabled, default}` |

- `PhotoOut`: + `media`, + `video: null | {duration_ms, width, height, container, codec, playable, strip: bool, export_as, subtitles, scan,
  progress: 0..1, scan_error, faces: bool}`. `width`/`height` are for display (square pixels).
- `FaceOut`: + `at_ms`, `seconds`, null for photos. Videos list by `seconds`, longest first.
- 409 `not_for_video` for a single video: `rotation`, `colour`, `dust` in PATCH; dust editing; `POST …/faces`. In a batch PATCH videos are left
  alone, as m36 does for photos without an original. `POST …/faces/detect` queues the scan with faces.
- `GET /api/discs/{id}/photos`: + `videos: {new, new_bytes, known, deleted, lost, failed, partly}` and in `import` + `videos_total`,
  `videos_added` (more fields: "As built" under t05). `POST`: + `videos: bool = true`. Space needed: m36's sum + video bytes + 2 x the largest video.
- `DiscFileOut`: + `item`.

`/video` sends a disc's bytes from our origin: always our own MIME table, `X-Content-Type-Options: nosniff`, attachment unless `playable`.

### Faces

1. Each frame through `faces.detect` (YuNet + `MIN_BOX`), each face to a vector by the active model.
2. A face joins the cluster whose mean vector is nearest, at or above `threshold(model) + LIKELY_MARGIN / 2`; else it starts one. Two faces of
   one frame never share a cluster. State between slices: `faces.npz` (vectors, best 112 px crop, counts), at most 200 clusters.
3. At the end: clusters whose best match is the same person at the auto-tag bar are merged. Dropped: seen in one frame only, unless
   that is all there is. The 30 with most screen time stay.
4. Each becomes one `PhotoFace` through `faces.add_face` with its best crop (largest box x sharpness), `at_ms`, `seconds` = 2 x frames;
   then `faces.auto_tag` as today.
5. Looking again: faces with a name or `confirmed` stay and get new `seconds`; the unnamed ones are replaced.

`shortcut:` a face marked "Not a face" can come back after "Look again"; store its vector if users ask.

### Export of a video

| Data | Tags (MP4, MOV) | Sidecar |
|---|---|---|
| exact date | `XMP-exif:DateTimeOriginal`, `QuickTime:CreateDate/ModifyDate/TrackCreateDate/MediaCreateDate`, `Keys:CreationDate` | XMP |
| month, year | `XMP-photoshop:DateCreated` only | XMP |
| place | `Keys:GPSCoordinates`, `XMP-exif:GPSLatitude/GPSLongitude`, the XMP place names of `build_tags` | XMP |
| description | `XMP-dc:Description`, `ItemList:Description` | XMP |
| people | `XMP-iptcExt:PersonInImage`, `XMP-digiKam:TagsList` `People/<name>`, `XMP-dc:Subject`, `Keys:Keywords` | XMP |

- When the file's own date or place stays is m36's table. No `RegionInfo`: a region belongs to one still picture.
  In Immich the people of a video therefore arrive as tags, not as faces.
- Names: the template with `.mp4`, `.mov` or the original extension (`.asf` becomes `.wmv`, the same format, which Immich takes).
- `transports.Transport.put(…, sidecar: Path | None = None)`: Immich sends it as `sidecarData`; the others store `<name>.xmp` first, then the
  video. `MIME` gets the video types; Immich's read timeout is 600 s for a video.
- `metadata._exiftool(*args, timeout=120)`: for videos 120 s + 1 s per 5 MB, with `-api largefilesupport=1`.
- Free space before a remux: 2.1 x the file + `CHUNK_FREE`, else `disk_full` for this video only.
- The original's `sha256` goes to `known_files` after the target confirmed, as in m36.

## Tasks, release 1

Order: **t01, t02** in parallel; **t03, t04, t06a** in parallel; **t05, t06b, t08** in parallel; then **t07**; then **t09**; **t10a**; **t10b**; **t11**.
Tasks named together touch different files. t09, t10a and t10b share the message files, so one after the other.

### t01 Schema
Files: `models.py`, `migrations/versions/0019_videos.py`; test `test_schema.py`.
- [ ] A 0018 database with scan photos, disc photos, faces and an export keeps all; every photo is `media = 'photo'`.
- [ ] Deleting a video's photo deletes its `videos` row; the CHECKs refuse other values.

### t02 ffmpeg in the image, test clips
Files: create `docker/build-ffmpeg.sh`, `scripts/dev_ffmpeg.sh`, `scripts/make_video_clips.sh`, `apps/api/tests/clips/*` + `SOURCES.md`; modify
`docker/Dockerfile`, `apps/api/tests/conftest.py`, `apps/api/CLAUDE.md`.
- ffmpeg 7.1.6 from ffmpeg.org, sha256 `d1406dea139dba8b99409d78222272fe25fe30cc5dad7e11c70874f45e4ed17f`; compare with the project's
  signature once. The configure line is in the appendix. Cross-compiled for `TARGETARCH` like `build-ripper.sh`. `ffmpeg`, `ffprobe`,
  `COPYING.LGPLv2.1` and a file with source address and configure line go to `/app/bin`.
- The clips are made once with Debian's ffmpeg in a container, 160x120, 6-12 s, under 3 MB together, and committed: DVD with AC-3; a title of
  three VOBs with restarting clocks; DVD with LPCM; the same VOB with a zeroed start and hole; XviD with packed B-frames; DivX 3; DV; MJPEG with
  ADPCM; MTS; H.264/AAC MP4; WMV; and, at 640x480, two faces moving over the picture, one leaving halfway. `tests/fixtures/faces` has only
  `armstrong.jpg`: add a second public-domain portrait with its source and licence line (one of those named in
  `docs/screenshots/SOURCES.md`).
- `dev_ffmpeg.sh` copies the tools out of the image into `~/.cache/immascan/ffmpeg`, like `dev_exiftool.sh`; without them the video tests skip
  with that reason. A system ffmpeg is not used: it can do more than ours.
- [ ] Both architectures build; `ffmpeg -protocols` lists only file and pipe; `-L` says LGPL; the image grows by less than 30 MB.
- [ ] `check_fixtures.py` and `leak_scan.py` pass.

### t03 video_tools
Files: create `video_tools.py`; test `test_video_tools.py`.
- [ ] `demuxer` for every clip; a text file and a ZIP give None; a VOB with a zeroed start gives `mpeg`.
- [ ] For every clip: container and sound as in the rulings; after `remux` equal packets, all decoded frames equal
      (`-fps_mode passthrough`), picture and sound start within 0.01 s of the source, and the frame at 3 s equal to the source's.
      Only the packed XviD clip is left out of the last one (see Risks).
- [ ] Joined title: duration within 0.2 s of the sum; the last frame of `frames` is less than 3 s from the end.
- [ ] A remux whose output is cut by one packet (patched) raises `changed`.
- [ ] Playlist as `.vob` with a local HTTP server listening: error code, no request arrives. SDP as `.mpg`: the same.
- [ ] 16000x16000 MJPEG: `unreadable` within 5 s. An endless pipe: `timeout`, no process left. Output over the limit: `no_space`.
- [ ] LPCM and ADPCM: samples equal before and after.
- As built, for t05, t06b and t08:
  - A video whose demuxer is `mov` is an MP4 or MOV already: `plan` says which, `remux` is not needed.
  - First picture of any original: `frames(src, demuxer, 0, 4, …)`, the last one. Later start times only from a remuxed file or an original
    that is no MPEG-PS or -TS. Frames near the end of a slice belong to it only before `seconds`.
  - A PS or TS whose sound no MP4 or MOV holds is `original`; `remux(src, work, p, Plan("mp4"))` then gives the picture alone, to look through.
  - After a hole at the start the rest of a torn AC-3 frame is left out by ffmpeg; `remux` accepts exactly that and nothing else.
  - MP3 under 16 kHz goes into MOV (ffmpeg refuses it in MP4). A DV tape's time code is not kept (ffmpeg fails on it).
  - A missing binary is `JobError("ffmpeg_missing")`, a fault of the installation, not of the video.
  - Test clips: conftest's `clip("dvd_ac3.vob")`; `title.vob` is the joined title, `dv.dv` is unpacked. They skip without `scripts/dev_ffmpeg.sh`.

### t04 Video items on a disc
Files: `disc_files.py`; test `test_disc_files.py`.
`video_items(paths) -> dict[path, item | None]`: `VIDEO_TS/VTS_nn_1…9.VOB` in any letter case is one item named after `_1` (or the lowest there is);
`VIDEO_TS.VOB` and `VTS_nn_0.VOB` are menus. `item_content(image, rows)` chains `content()`; `item_bad(rows)` shifts the bad ranges.
- [ ] Two title sets, menus, a missing `_2`, ten loose MPGs, `AUDIO_TS`, lower-case names: the right items.
- [ ] Item bytes = the VOBs joined; bad ranges land at the right offsets; a set with only lost files is `lost`.
- [ ] A re-index keeps the hashes of unchanged items and drops the one whose second VOB changed.
- [ ] `disc_hash` hashes 64 MB of an item per slice at least and `Again`; photos come first.
- As built: `video_items` works on a `VIDEO_TS` folder at any depth; a second file for a part that is taken (same name again, or `vts_01_1.vob`)
  is an item of its own, so a set never has more than nine files and nothing is dropped. t05 gets the items of a disc with `item_rows(rows)` (rows in
  id order, `list[list[row]]`; hash and `import_error` on the first row of each) and leaves out those with `item_lost(rows)`.
- Videos share the disc's hash budget after the photos; no 2 GB limit, but an item larger than the disc is `too_large`.
- Photos do not wait for videos: `disc_photos.photo_jobs` leaves out a `disc_hash` job that has only videos left, for `checking`, `POST` and
  the import; it goes by the photo rows without a hash. `disc_files.hash_job(payload, photos_done)` calls `photos_done` before the first video, also
  in a job that has only videos: m36's import of better copies hangs on it. The end of the job, and of an import of new files, looks once more.
- The hash of a video is `disc_files.Chain`: up to 64 MB its sha256, then the sha256 of (hash so far + the next 64 MB), and so on. So a slice can end
  inside a file of many GB. It is only compared with others of its kind; it is not the sha256 of the file.
- With its first video a `disc_hash` or `disc_import` job marks its payload `last` (`jobs.remember`): `jobs.LAST` goes after `photo_analyse`, so one
  worker finishes the photos first. `video_scan` takes turns with them. A job that others wait for at a normal place must not stay `last`, or a single
  worker never gets to it: `disc_files.renew` (another index of the disc, a second hash job, a later disc with the same photo).
- A `.dat` is looked at (4 KB) by the index, and by the hash job for discs indexed before: `not_video` only if it is under 1 MB or text;
  a raw Video CD track is `unreadable` (failed); anything else is `unknown_data`, in `videos.unknown`, and keeps the disc from `finished`.
- At most 5,000 rows of a disc belong to a video, `.dat` last (`MAX_VIDEOS`); the others are `too_many`, in `videos.skipped`, and keep it from `finished`.
- `POST` queues the hash again for videos too, also when no photo is new (the import then ends at once, until t05 takes the videos).
- A missing file of a set (no `_2`, or no `_1`) is damage: `item_damaged(rows)` is what t05 stores as `damaged_bytes`; the gap counts as the largest
  file of the set, so a later read that finds it is the better one. It is not in `item_bad`. Files missing after the last one cannot be seen.
- `_set_error` changes photo rows only; t05 needs the same for videos.
- Discs indexed before m37 get their items at the start of the app (`queue_missing_hashes`).
- `GET /api/discs/{id}/files/{file_id}?item=true` sends the whole item (for t09).

### t05 Import
Files: `disc_photos.py`, `discs.py`; create `video_import.py`; tests `test_disc_photos.py`, `test_video_import.py`.
- Per item: copy with fsync, `demuxer`, `probe`, exiftool for date, place and camera (first tags only, no `-ee`), one frame near 3 s as first
  poster (a grey tile when none decodes), rows in one commit, `scan = 'waiting'`; the end queues one `video_scan`.
- `file_date` = the disc's time stamp of the first file. Accept, doubtful dates, albums, known and deleted hashes: m36's rules.
- A retry that recovers more replaces the file under m36 t08's conditions and sets `scan = 'waiting'`; names stay.
- [ ] A disc with 2 photos, a DVD title and an AVI: 4 items; with `videos: false` 2; a second POST adds the other 2.
- [ ] The same AVI on a second disc is known; still after export, cleanup and deleting the first disc.
- [ ] A `.dat` with text is `not_video` and not in `failed`; a broken AVI is `unreadable` and downloadable.
- [ ] A damaged VOB imports with `damaged_bytes`; after a better read the same id has the new file and its named face.
- [ ] Disk full while copying: `disk_full`, no row without a file, no half file.
- [ ] Deleting the disc keeps the video; `finished` needs the videos exported too.
- As built, for t07 to t09:
  - `POST /api/discs/{id}/photos` takes `videos: bool = true`; `POST /api/discs/photos` (all discs) always takes them. The import waits for the hashes of
    the videos after its photos are in.
  - `GET …/photos`: `videos` also has `unchecked` (no hash yet; an import checks and takes them). In `import`, `total`, `added`, `copies`, `completed` and
    `failed` stay those of the photos, and `videos_total`, `videos_added`, `videos_copies`, `videos_completed`, `videos_failed` are the same for
    videos; `held` counts both. `GET /api/discs/photos`: + `new_videos` for each disc.
  - `not_video` only for a `.dat` (see t04); it is in no count. Any other file that does not open is `unreadable`, in `failed`, and keeps the disc from `finished`: its image
    may be the only copy. `no_memory`, `timeout` and a lost worker are `crashed`: failed, and in `videos.retry`. Only an import with `retry: true`, or
    other bytes after another read, tries it again; "All discs" never does. `GET /api/discs/photos` has `new_videos` at the top too, each video once.
  - The copy goes to `discs/<id>/video-<sha256>.part`, 64 MB per slice at least, and goes on there in the next slice if the file has exactly the
    length that was noted. Then the copy is read once, in the same steps, and must have the disc's hash; else the video is `crashed` (`retry`) and stays on the
    disc. The turn of low-memory mode is taken for the probe and the first poster only, and only then is the file marked `trying`: waiting and copying blame nobody.
  - An import of better copies, which starts by itself, counts on from the user's import, whose `status` and `error` come back when it is done.
  - Not sliced: the comparison of a better copy with the video that is here (it reads the file once; a title of equal files up to three times, for at
    most three earlier copies), and the remux in `video_scan`.
  - The first poster is the last frame of the first 4 s. Nothing is remuxed at import, so a video that opens is never refused.
  - Dates: `CreationDate`, else `DateTimeOriginal`, else `CreateDate` (UTC from some cameras, taken as it is). Not the date in a WMV: that of its encoding.
  - A video always has `colour = {"enabled": false}` and `analysed = DONE`; `analyse.again` sets DONE photos back, so t07 has to leave videos out there.
  - A better read of the same disc goes in by itself after its check, also when a file turns up between two of a title set. One that turns up before the
    first (another path) or after the last (nobody knew that it was missing) makes a second, longer video. `scan` is then `waiting`, `scan_faces` stays.

### t06a Grouping faces (pure functions)
Files: create `video_faces.py`; test `test_video_faces.py`. Consumes `faces.detect` (`faces.py:202`) and `faces.aligned` (`:152`) output; no database.
```python
class Clusters:                                   # Clusters(bar, model_id); save(path) / Clusters.load(path): faces.npz, holds both
    def add(self, at_ms: int, found: list[Found]) -> None      # Found = box, crop, vector, size
    def finish(self, person_of: Callable[[Vector], str | None]) -> list[Cluster]   # at_ms, seconds, box, crop, vector
```
- As built: `bar` is the number of step 2 (`threshold(model) + LIKELY_MARGIN / 2`), given by t06b. `Found.size` is the area of the box in one unit
  for the whole video. `at_ms` and `box` are the first frame the face was seen in ("first at"); the crop is the best one, often from another frame.
- `add` takes all faces of a frame at once, frames in order, and skips a frame it already has: t06b saves the file first, then commits
  `position_ms`. All vectors must be of one model: when `model_id` is not the active one after `load`, t06b starts the faces again.
- Over 200 clusters the one seen in the fewest frames goes, those of the current frame last. Two clusters with the same person stay two
  when both are in one frame.
- [ ] Made-up vectors: two people apart; one person with a gap is one; two faces in one frame are never one; 500 one-frame faces stay
      under the cap; two clusters with the same `person_of` become one with the seconds of both.
- [ ] Saved and loaded between any two frames gives the same result as in one go.

### t06b Looking through a video
Files: create `video_scan.py`; modify `faces.py`, `people.py`, `jobs.py` (`LOW`, `:36`), `lowmem.py` (`HEAVY`, `:50`); test `test_video_scan.py`.
- `faces.enqueue_detect` (`faces.py:711`) sends a video to `video_scan`; `people._erase` (`people.py:238`) then works unchanged. `add_face` (`:568`) and
  `auto_tag` (`:458`, one face per person and photo) are used as they are; `add_face` gets `at_ms` and `seconds`. `video_scan.router` holds the setting.
- Poster: of the ten strip frames the one with the most detail whose mean brightness is 30 to 225.
- [ ] Clip with two faces: two `PhotoFace` rows with crop file, embedding and `model_id`, `seconds` within 4 s of the truth; `data/work` is empty.
- [ ] A slice of 0 s: `Again` until done, same rows as in one go. A process killed in slice 2 goes on; killed twice: `failed`, the next video runs.
- [ ] Faces off: poster and strip, no rows, no model loaded. Low-memory default is off; an explicit setting wins.
- [ ] Looking again keeps a named face and does not double the others.
- [ ] A deleted video ends its scan quietly. `runner_key_missing` ends as for photos (`faces.py:726`).

- As built: `video_scan.enqueue(db)` after new rows (t05), `look(db, photo_id, faces)` for the route (t07), `wanted(db)` for `scan_faces` at import (t05).
  `scan_error`: a `video_tools` code or `crashed`; `no_memory` is tried once more. A face model that is down, a full disk or a missing ffmpeg fail the
  job, and the video keeps its place. Stored is the group's mean vector. A face with "Not this person" stays like a named one.
- "Delete all face data" ends the searches that have begun or repeat one (`scan_faces` false); a new video is still searched, like a new photo.
- The job clears `data/work/*` of videos not being looked through; it leaves `export-*` alone (t08).
- `lowmem.HEAVY` comes with m34: add `video_scan` at the rebase.

### t07 Videos inside the app
Files: create `videos.py` (routes, `VideoOut`); modify `photos.py`, `photo_meta.py`, `restore.py`, `analyse.py`, `cleanup.py`, `main.py`; tests
`test_videos.py`, `test_photos.py`, `test_cleanup.py`.
- Touch points: `PhotoOut` (`photos.py:39`), `patch_photo` (`:139`), `patch_photos` (`:196`), `get_image` (`:265`); `queue_missing_renders`
  (`restore.py:1034`), `enqueue_render` (`:952`), `enqueue_dust` (`:1239`); `clear_photos` (`cleanup.py:47`); routers at `main.py:157`.
- [ ] Every route and code of the table; Range gives 206; `playable` only for the MP4 clip; everything else is an attachment.
- [ ] No `photo_render`, `photo_ocr`, `photo_dust` or `photo_analyse` ever takes a video, also after a restart, a new embedding model, and with global colour, dust
      and OCR on.
- [ ] Batch PATCH with a photo and a video: date and place on both, rotation only on the photo.
- [ ] Cleanup and delete remove file, strip and work folder, keep named samples, and write `known_files`.
- As built, for t10a and t10b:
  - `playable`: demuxer `mov`, H.264, every sound track AAC or MP3; sent as `video/mp4`, also a .mov. Everything else is an `application/octet-stream`
    attachment under its name on the disc, and so is a playable one with `?download=true`. 10-bit H.264 is not told apart: the player needs an error text.
  - `video_busy`: the same look is already waiting or running in an open job. Asking for it with the other `faces`, or after its job failed, is a 202.
  - Also 409 `not_for_video`: `PATCH /api/faces/{id}` with a `box` (its frame is not kept), `GET` and `PUT …/dustmask`. Naming, stage, "Not this person"
    and delete work as for photos. The `colour/*` reads answer for the poster; nothing in the app asks for them.
  - The border read (`photo_ocr`) is only queued for the prints of a scan. A batch PATCH has no rotation field: single PATCH refuses it.
  - `strip` turns true with the first `duration_ms`; after a better read both start anew.
  - The routes and tests are in `videos.py` and `test_videos.py`; `test_photos.py` and `test_cleanup.py` needed no change.
  - Low-memory mode: `disc_import` left `lowmem.HEAVY` and takes its own turns, not while it copies a video. `video_scan` stays: ffmpeg takes 104 MB, so
    remuxing a whole DVD title still holds the turn for minutes, and a login then waits up to 50 s.

### t08 Export
Files: `metadata.py`, `exports.py`, `transports.py`; create `video_export.py`; tests `test_video_export.py`, `test_export.py`.
- Touch points: `_send_one` (`exports.py:431`, `/tmp` folder at `:447`), `named_faces` (`:216`), `_exiftool` with its fixed 120 s (`metadata.py:153`),
  `build_tags` (`:55`), `MIME` (`transports.py:393`, unknown types are sent as image/jpeg at `:448`), the 60 s client (`:401`), `put` of the five classes.
- `_send_one` branches on `media` before it opens its `/tmp` folder. `metadata.video_tags(photo, names)`; `write_video(src, dst, …)` compares every tag
  it wrote with what it reads back; `write_sidecar(dst, …)`.
- [ ] MP4 (from VOB, AVI, MTS), MOV (DV, DivX 3), untouched MP4, and sidecar (WMV): every row of the table read back with exiftool, Turkish
      names included; packets equal to the original's.
- [ ] `unsure` from the export's own remux, not only `export_as` from the scan (which may not have run): the original with a sidecar goes out,
      `export_as` becomes `original`, and that original is never offered for deletion.
- [ ] A tag that is not there after writing fails the export (patched exiftool).
- [ ] MP4 with a camera date: kept while untouched, replaced after a change, gone after clearing.
- [ ] `strip_faces`: no name anywhere in the file (search the bytes).
- [ ] A changed packet hash: failed, original there, photo not exported, work folder gone; a retry sends it.
- [ ] Folder, SFTP, Immich stub: names, MIME type, `sidecarData`; the others have `.xmp`. Two videos with one name get two names.
- [ ] 1 GB free for a 3 GB file (patched): `disk_full`, the other photos of the job are sent.
- As built, for t07, t09 and t10b:
  - `video_export.prepare` gives the file to send, its ending and the sidecar or none; `exports._send_video` names and sends it. The picture options (format,
    quality, `include_master`) do nothing for a video; `strip_faces` does.
  - An MP4 or MOV whose own date, place, description or names have to go is packed anew without any of its metadata (`remux(bare=True)`), then tagged: nothing
    hidden stays. Its camera comes along, its title and author too unless names go. Otherwise its tags change in a copy. A value the file never had is only added.
  - The original with a sidecar goes out for `unsure`, `unreadable` and a file exiftool does not write into. `changed`, `timeout`, `no_memory` (error `video_failed`,
    a new code for the web) and a tag that is not there afterwards (`metadata_failed`) fail once; the user's retry sends the original.
    `export_as` becomes `original` only for `unsure` and `unreadable` of a file that is no MP4 or MOV.
  - An original that exiftool finds a removed date, a removed or moved place, or (with `strip_faces`) a name in does not go out unasked: the item fails with
    `video_keeps_data`, and only the user's yes to that code sends it. If a remux without any text exists but took no tags, that goes with a sidecar instead.
    A date that was only corrected does not count (the sidecar has the right one), nor does a title without a name of the photo's people.
    What a remux made anew holds is compared with a list of what may be there (`came_through`), like the photos of m36.
  - A camcorder's date or place inside the picture stream (AVCHD, DV, in any container) stays in a remux, whose packets are those of the source. If one is
    there that the user took back, the item needs the yes too; then the tagged MP4 or MOV goes out. H.264: the whole file is searched for the camcorder's
    SEI message (`picture_stream`, 2 GB in 4 s from memory), also when a packet border splits it; exiftool reads each different message. DV: one picture
    each of 8 places. What cannot be told counts as there. A date or place that ImmaScan never showed was not removed: no question.
  - Names in a title: the name and each word of it from three letters, at the start of a word, not in Make and Model. Turkish İ, I, ı, i are one letter,
    marks do not count, a letter that is not ASCII may read as "?" or two of them, and the text is also read in the usual code pages (UTF-8, Windows 1251 to
    1256). A title with no readable letter counts as no name: else every title in another alphabet would need a yes.
  - Limits for the README: a date or place inside the picture is not found in HDV, and in a DV recording that has it in a few places only. Camcorder files can
    carry a recording time that ImmaScan does not show, and it does not ask about that one.
  - Nothing deletes an original because a remux has everything. The usual clean-up deletes a video after the target confirmed what was sent.
  - Endings of an original that Immich refuses change: `.asf` to `.wmv`; `.dat`, `.vro` and `.m2v` by what is in them.
  - The yes: `POST /api/exports/{id}/retry` (202 with the job; 409 `job_not_failed`, `export_not_failed`) stores `exports.agreed`, a digest of the photo's
    metadata and `strip_faces` at that moment. The next send of that row uses it up; after an edit it does not count. A retry of the job leaves rows with `video_keeps_data` alone (409 `nothing_to_retry` if there are no others). `GET /api/exports/summary` has
    `held` and lists them first; `GET /api/exports/candidates` has `media` and `looking` (its faces are still being searched).
  - What a file was made from (`exports._content`: metadata, corrections, named faces) is read before, right before the upload, and under the write lock
    after it. If it changed, the row is queued again and the photo is not `exported`; photos too. After a change during the upload itself Immich has two assets,
    the older with the old text: it knows a file by its content.
  - A connection that was silent for 5 s is replaced before it is used. If the target is gone by then, its other rows fail without being prepared.
  - `exports.sidecar` is the size of the XMP sent. An old one of ours goes before the next send; one changed since (photo programs write there) stops a send
    that has none with `old_file_left`, and gives a send that has one another name.
  - A sidecar that is at the target already and not ours counts like a taken name. QuickTime dates only for 1905 to 2039; other years are in the XMP only.
  - A video or photo deleted while its job runs no longer stops the job. 2 h of video in a 320 MB cgroup without swap: no OOM, exiftool 77 MB, ffmpeg 39 MB.

### t09 Disc page (web)
Files: `disc-photos.tsx`, `disc-files.tsx`, `lib/discs.ts`, `lib/errors.ts`, `messages/{en,tr}.json`; test `lib/discs.test.ts`.
- The Video CD note (`disc-view.tsx:106`) stays.
- [ ] The section's text for photos only, videos only, both, and copying; a title is one line whose download has all its bytes.

### t10a Review of a video (web)
Files: create `components/video-stage.tsx`, `video-faces.tsx`, `lib/video.ts`; modify `review/page.tsx`, `editor-tabs.tsx`, `face-panel.tsx`,
`messages/{en,tr}.json`; test `lib/video.test.ts`.
- In `review/page.tsx`: `VideoStage` instead of `<Compare>` (`:750`); `EditorTabs` (`:792`) gets `hidden={['colour', 'dust', 'crop']}`; the keys `[` and `]`
  (`:600`), `rotate` (`:456`) and `useFaceEditor` (`:380`, its F key is in `face-editor.tsx:316`) are off for a video.
- The naming part of `face-panel.tsx` (from `suggestions` on) moves into its own component that both lists use.
- [ ] `length(ms)`, `screenTime(s)` and the notes of a video for each state, EN and TR.
- [ ] A photo's Review is unchanged (existing e2e). `[`, `]` and `F` do nothing on a video.
- [ ] Player, strip and face cards are reachable by keyboard; axe is clean in both themes.

### t10b Gallery, Export, Settings (web)
Files: create `components/video-settings.tsx`; modify `gallery/page.tsx` (`:41`), `filmstrip.tsx`, `export-send.tsx` (notes after the format field, `:125`),
`settings/page.tsx` (after `<AutoTagSettings />`), `messages/{en,tr}.json`.
- [ ] The badge has a text for screen readers ("Video, 12 minutes"). The export notes appear only with videos picked.
- [ ] The setting shows the default of the machine and keeps a change after a reload.

### Final review: film endings and the delete offer
- As built: `disc_files.KINDS["video"]` has all usual film endings, also those our ffmpeg has no demuxer for (FLV, RealMedia, Ogg, MXF): they fail
  as `unreadable` and hold `finished` back. `.dat .ts .mod .dif` (`MAYBE_DATA`) are judged by their first bytes. A film whose ending says nothing
  to others is sent under the one of its format (`video_export.ENDINGS`). 0019 (changed in place) turns the rows v1.30.0 called "other" into
  videos and counts anew; `_name_items` and the hash job of the next start do the rest. A development database that already ran 0019 does not get it.
- `DiscPhotosOut.others`, `ListedDisc.others`: files that go with the disc and are not in ImmaScan, without DVD menu parts and what computers leave
  behind (`NOISE`). The banner, the disc's page and both delete questions name the number.
- `VideoOut.scan` and `Candidate.looking`: a video that waits while neither a `video_scan` nor a `disc_import` is open reads as failed ("Look
  again"); its row stays `waiting`, so the next start or import still takes it.

### t11 End to end, Pi check, docs
Files: `e2e/fake_indexer.py`, `e2e/discs.spec.ts`, `scripts/pi_bench.py`, `docs/DECISIONS.md`, `BACKLOG.md`, README, `CHANGELOG`, component `CLAUDE.md`s.
- [ ] e2e: a disc with a DVD title → import → name the face → Ready → export to a folder → exiftool shows the name; EN and TR.
- [ ] `pi_bench.py --app` under the m34 cap: a one-hour, 3.5 GB title, faces off and on. No OOM kill, the web answers, a scan starts within
      a slice. Record times and peak.
- [ ] Full gate; image size before and after in the changelog.
- As built: `pi_bench.py --app IMAGE --disc 3 --title 1024` makes a one-hour title of 1 GB instead of 3.5: the peaks do not grow with it (100 MB and
  5 minutes: 268 MB anonymous memory; 1 GB and 60 minutes: 265 MB). Image of b74ea32, 320 MB, no swap, on a PC with other work: no OOM kill, 2019 web
  requests, none lost, slowest 0.1 s; slowest login 50.3 s. Read 61 s, list and check 21 s, import and first look 73 s, faces 776 s (2 people), export
  105 s. A page waited 6 s (check), 12 s (import), 16 s (first look), 35 s (faces: a step of 120 s of video takes 26 s there, longer than a
  slice) and 85 s (export: one step, see BACKLOG). That run ended as FAIL: the bench allowed 30 s for every kind.
  Memory is fine, "a scan starts within a slice" is not met. Afterwards the limit became 50 s for the kinds that have slices (one slice and one
  step), and the export's wait is only shown; not run again. Open: is that enough, or are the steps to be made shorter?
- 4K 10-bit HEVC in the same 320 MB: the kernel ends ffmpeg three times, never the app; the video is in, `no_memory`, and can be exported.
- Image, unpacked amd64: 1,430,736,853 bytes in v1.30.0, 1,460,254,253 with ffmpeg.

## Release 2: Video CD and DVD-VR (outline; to be planned in full when it starts)

**Raw sectors.** `data/discs/<id>/video.bin`, sparse, sector `lba` at `lba * 2352`; `map.json` unchanged (one state per sector).
`DiscInfo` gains `raw: bool` (default false; true from readers that can do it), so older readers keep working and the page says "Update the disc
reader to read Video CD tracks". `PUT /api/agent/discs/{id}/sectors/{lba}?raw=true`: body a multiple of 2352, only inside a `video_cd` track, else
422 `bad_sectors`; the plain form is refused there when `raw` is set.
m35 stored these tracks as **good zeros** (`drive/linux.rs:573`). `discs._begin` therefore sets them to unread when the reader is raw and `video.bin` is
missing: the one exception to "good never changes"; they hold no data.
The index gives such a file `"raw": true` with extents in `video.bin`; `disc_files.raw`. ffmpeg reads raw sectors as they are (spike).

**DVD-VR.** The disc's index has no public specification and the known readers are GPL. Ruling: split at restarts of the pack clock
(public MPEG standard), in the indexer: `VR_MOVIE/recording_01.vro`, … with their extents. Then server and web need nothing new. Dates and titles
from the index only if the user has a real disc and it can be read without copying GPL code.

| Task | Files | Main checks |
|---|---|---|
| r1 READ CD | `core/src/drive/`, `recover.rs`, `lib.rs` | 0xBE with 2352 bytes from raw tracks, bad sectors by the same passes; mixed disc: data track byte-identical to today; bench on QEMU's IDE drive |
| r2 Channel | `agent/src/`, `agents.py`, `discs.py`, `disc_store.py`, migration | old reader unchanged; raw body checks; m35 image re-read once; free space counts both files |
| r3 Index | `core/src/index.rs`, `disc_files.py` | `.DAT` whole, damaged, lost; segment items in the data track stay damaged; download equals the raw file |
| r4 VRO | create `core/src/vro.rs` | three recordings with restarts, a hole at a border, one recording, garbage; within the read budget |
| r5 Web | disc page texts | the note goes away for raw readers |
| r6 End to end, docs | bench, e2e | image of a generated VCD → import → MP4 with equal packets |

r1 and r4 can run together, then r2 and r3, then r5, r6.

## Where the design does not survive, with rulings

1. **"Falls back to MKV + XMP sidecar"**: exiftool cannot write MKV, so MKV adds a conversion and no metadata. Ruling: MOV as second container; what
   MOV cannot hold (WMV) stays the original file + `.xmp`.
2. **LPCM as a reason for MKV**: MKV refuses DVD LPCM too. Ruling: unpack to PCM, bit for bit the same samples.
3. **"ffmpeg as Debian ships it"**: 412 MB more on 1.35 GB, GPL, with network code. Ruling: own build, 20 MB, LGPL, no network (question 2).
4. **DVD-VR "from the disc's own index"**: not possible without GPL code or a paid specification. Ruling: clock restarts, release 2.
5. **"One per 2 s plus scene changes"**: one frame per 2 s already finds everyone who is on screen for a few seconds. Ruling: no scene detection.
6. **"One title = the VOB set"**: a title set can hold several titles, and a camcorder DVD often has all clips in one. Ruling: one item per set, as designed.
   The user may get one long video per DVD.
7. **Subtitles as `.sub/.idx`**: home DVDs hardly have them. Ruling: the second option of the design, left out with a note.
8. **Better bytes from another disc** (m36 t08): comparing gigabytes per candidate. Ruling: for videos only a retry of the same disc improves the file.

## Questions for the user (we build on the default)

1. Do you have Video CDs, or DVDs from a set-top recorder (DVD-RAM, DVD-RW in "VR mode")? If not, release 2 can wait.
   **Default: videos first, release 2 after the Mac version.**
2. Our own small ffmpeg (20 MB, we raise its version ourselves) or Debian's package (412 MB, updated with every image)? **Default: our own.**
3. Windows Media files (.wmv) cannot hold the details: original file plus `.xmp`? **Default: yes.** The other way is re-encoding, which loses quality.
4. "Accept all" also imports the videos, with a checkbox to leave them out? **Default: yes.** A DVD needs its size a second time until the disc is deleted.

## Out

- Trimming, turning, colour, a low-resolution copy for playback, choosing another poster frame.
- Uploading video files from a computer: m37 takes videos from discs only.
- Carving videos from discs without a directory (BACKLOG); audio CDs; encrypted DVDs.
- A photo/video filter in the Gallery; similar-video search; boxes in the player; Immich faces from a video.

## Risks and what cannot be tested here

- All clips are generated. Real camcorder and recorder DVDs, old DivX files and AVCHD cameras may break a rule above: ask the user for one real disc of each
  kind before the release.
- XviD files with packed B-frames: exact from the start, but in our test clip a jump in the exported file can show a broken picture until the next key frame. The clip
  itself already marks an empty packet as a key frame; real files may not. Look at one before writing a repair.
- A title with 4:3 and 16:9 parts gets the shape of its first part.
- Remux and packet check are one step, not sliced: on a Pi with an SD card several minutes per DVD, in which a scan waits.
- Face grouping has no measured quality; the bars are the photo bars. Two people may share a card, one person may have several.
- Immich was read, not run: upload one video with a place and one with a sidecar to a real server. Its current upload form no longer lists
  `deviceAssetId`, which we send today (`transports.py:434`) for photos too; whether it refuses unknown fields is not known. Check this **before m36**.
- LPCM above 16 bit was not tested. Pi times are estimates from the simulation factors.
- ffmpeg is a large parser of hostile files. The limits hold memory, time and disk; the container (read-only, no capabilities) holds the rest. Our own build
  needs a look at ffmpeg's security page at each release; put it on the release checklist.

## Appendix: configure line

The spike's build had this plus a few unused parts (FLV, Cinepak-era extras, PNG, test filters). t02 rebuilds and runs all clips again.

```
--disable-everything --disable-network --disable-autodetect --enable-zlib --disable-doc --disable-ffplay --disable-avdevice
--enable-protocol=file,pipe
--enable-demuxer=mpegps,mpegts,mpegvideo,avi,mov,matroska,asf,dv,m4v,h264
--enable-muxer=mp4,mov,null,image2,image2pipe,framemd5,streamhash,rawvideo,mpegts
--enable-decoder=mpeg1video,mpeg2video,mpeg4,msmpeg4v1,msmpeg4v2,msmpeg4v3,h263,h263i,h263p,h264,hevc,mjpeg,mjpegb,dvvideo,wmv1,wmv2,wmv3,
  vc1,cinepak,indeo2,indeo3,indeo4,indeo5,rawvideo,svq1,svq3,vp8,vp9,huffyuv,msvideo1,rpza,msrle,pcm_*,adpcm_*,ac3,eac3,mp2,mp3,aac,wmav1,wmav2,
  amrnb,amrwb,vorbis,opus,qdm2,gsm,gsm_ms
--enable-parser=mpegvideo,mpeg4video,h263,h264,hevc,mjpeg,ac3,mpegaudio,aac,vc1,dvd_nav,dvdsub,vp8,vp9
--enable-bsf=mpeg4_unpack_bframes,h264_mp4toannexb,hevc_mp4toannexb,extract_extradata,aac_adtstoasc,null,setts
--enable-encoder=mjpeg,rawvideo,pcm_s16le,pcm_s16be,pcm_s24le,pcm_s24be
--enable-filter=scale,estdif,select,null,anull,format,setsar,aresample
```
