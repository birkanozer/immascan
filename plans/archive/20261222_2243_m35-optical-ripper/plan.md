# m35 Optical Ripper Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:subagent-driven-development with the
> `feature-workflow` briefs. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Read a home backup CD or DVD, damaged or not, on the server's or a Linux computer's drive, keep
what was recovered on the server across interruptions, and list and download its files from a Disc page.

**Architecture:** A Rust binary `immascan-ripper` reads sectors and sends them over HTTP to the core API,
which owns the sparse image and the sector map. The agent follows a wanted state it polls. The same binary
(`index`) runs in the core image as a job and turns image + map into a file list of byte extents;
downloads stream those extents from the image.

**Tech Stack:** Rust (stable, pinned in `rust-toolchain.toml`; `ureq` + rustls, `serde`, `serde_json`,
`sha2`, `rustix` or `libc`), FastAPI, SQLAlchemy/Alembic, Next.js.

**Spec:** `design.md` (its Amendments win over the older text).

**Estimate:** 8 tasks, 3-5 h of agent work including reviews, gate and release (basis: 8 tasks at 20-35 min; comparable
multi-task milestones in this repo; the Rust recovery and UDF tasks are the uncertain part). Actual: about 4.5 h, 02:39 to 07:00 on 2026-12-23, including one out-of-memory restart

## Global Constraints

- Rust crates permissive only (MIT/Apache/BSD/Zlib/ISC/Unicode/Unlicense/CC0/CDLA-Permissive), enforced by
  `cargo deny check licenses`. No libcdio, no GPL code read or copied (ddrescue, libdvdread, kernel).
- No Rust on the host: `scripts/cargo.sh <args>` runs a digest-pinned `rust` container with cached volumes.
- Nothing holds an image or a file in memory: at most 4 MiB per chunk or copy buffer.
- Agent key: 256 random bits, only its SHA-256 on the server, never logged; 0600 file on the agent.
- The agent opens no port. The agent API can only poll, identify discs and send sectors.
- API returns codes, problem+json; UUIDv7 ids; UTC timestamps; EN source strings with TR.
- No real disc images, names or photos in git; test discs are generated.
- A range is good only after image data, then map, are fsynced. Good never turns into anything else.
- `feature/m34-zero-2w` is paused and also edits `jobs.py`, `main.py`, `config.py`, `docker/Dockerfile`,
  messages and `workflow-settings.tsx` (no migration): keep edits there small and additive. m35 takes
  migration 0017.

## Review Focus

1. Two different discs with an equal TOC and unreadable volume descriptors → never mixed in one image (t05).
2. Disc pulled out, or the USB drive unplugged, mid-read → "no medium", not thousands of bad sectors (t01).
3. Disk full on the server mid-read → the read stops with `disk_full`, image and map stay valid (t05).
4. File names with `../`, absolute paths, control characters, non-UTF-8 or duplicate names → safe, distinct
   zip entries (t03, t07).
5. Broken or looping directory records and extents beyond the disc → index ends, reports what it found (t03).

## Shared contracts

**Sector map** (`map.json`; the same JSON on the wire):
```json
{"v": 1, "sector_bytes": 2048, "sectors": 2295104, "ranges": [[0, 2048, "good"], [2048, 32, "bad"]]}
```
Ranges are `[lba, count, state]`, sorted, merged, covering `0..sectors`. States by rank:
`unread < skipped < bad < good`; a merge keeps the higher rank, except that `bad` may be reset to `skipped`
by a retry.

**Disc description** (`DiscInfo`): `{"media": "cd"|"dvd", "sector_bytes": 2048, "sectors": n, "label": str|null,
"sessions": [{"first_lba": n}], "tracks": [{"n": 1, "lba": n, "sectors": n, "kind": "data"|"audio"|"video_cd"}],
"volume_sha256": hex|null, "encrypted": bool}`. Identity = sha256 of canonical JSON of media, sectors, sessions,
tracks and volume_sha256.

**Agent API** (`Authorization: Bearer <key>`, `X-ImmaScan: 1`; 401 `agent_unknown`, 403 `agent_not_local`):

| Route | Body → answer |
|---|---|
| `POST /api/agent/pair` (no key; login rate limiter) | `{code, host, version, protocol}` → `{key, name}`; 403 `pairing_code_invalid` |
| `POST /api/agent/poll` | `{protocol: 1, version, drives: [{id, model, state, disc_id, pass, lba, bytes_per_s, error}]}` → `{want: [{drive, disc_id, mode: "read"\|"retry", run}], poll_s}`; 426 `agent_outdated` |
| `POST /api/agent/discs` | `{drive, info: DiscInfo}` → `{disc_id}` |
| `GET /api/agent/discs/{id}/map` | → map + `"check": [{"lba", "count", "sha256"}]` (0-3 good, non-zero ranges) |
| `POST /api/agent/discs/{id}/mismatch` | `{drive, info}` → `{disc_id}` (a new record) |
| `PUT /api/agent/discs/{id}/sectors/{lba}` | raw bytes, 1..=2048 sectors, `X-Sha256` → 204; 422 `chunk_invalid`, 507 `disk_full` |
| `POST /api/agent/discs/{id}/marks` | `{ranges: [[lba, count, "skipped"\|"bad"]]}` → 204 |
| `POST /api/agent/discs/{id}/finish` | `{run, outcome: "done"\|"no_medium"\|"drive_error"}` → 204 |

Drive `state`: `empty`, `loading`, `ready`, `reading`, `encrypted`, `unsupported`, `error`.

**User API** (session): `GET /api/discs` → `{agents: [{id, name, online, outdated, builtin, drives}], discs: [DiscOut]}`
with `DiscOut = {id, label, media, bytes, good_bytes, bad_bytes, state, want, strip, last_read_at, image_bytes,
counts, index_job}` (`strip`: 200 cells, the worst state in each); `POST /api/discs/{id}/read` and `/retry`
(`{drive, agent_id}`; 409 `disc_busy`, 507 `disk_full`), `POST …/stop`, `DELETE /api/discs/{id}`, `GET …/files?kind=&cursor=`,
`GET …/files/{fid}`, `GET …/files.zip?kind=`, `GET …/image`; `GET|POST|PATCH|DELETE /api/agents…`
(`POST /api/agents/code` → `{code, expires_at}`).

**Index manifest** (stdout of `immascan-ripper index IMAGE MAP DISC`, NDJSON): one line per file
`{"path": str, "size": n, "mtime": iso|null, "extents": [[byte_offset, length]], "bad": [[file_offset, length]]}`,
then `{"end": true, "filesystem": "udf"|"iso9660"|null, "warnings": [code]}`.

**Exact user API answers** (web and API are built in parallel against this):
```json
GET /api/discs
{"agents": [{"id": "…", "name": "Desktop", "online": true, "outdated": false, "builtin": false, "last_seen": "…Z",
   "drives": [{"id": "…", "model": "HL-DT-ST DVDRAM GP65", "state": "ready", "disc_id": "…|null", "error": null}]}],
 "discs": [{"id": "…", "label": "FOTO_2006|null", "media": "dvd", "bytes": 1, "good_bytes": 1, "bad_bytes": 0,
   "state": "new|reading|waiting|stopped|done", "last_error": null, "last_read_at": "…Z|null", "strip": ["good"],
   "progress": {"agent_id": "…", "drive": "…", "pass": 1, "lba": 1, "bytes_per_s": 1}, "image_bytes": 1,
   "skipped_tracks": 0, "counts": {"photo": 1, "video": 0, "other": 0, "damaged": 0}, "indexing": false}],
 "free_bytes": 1, "images_bytes": 1}
GET /api/discs/{id}        one such disc
GET /api/discs/{id}/files  {"items": [{"id": "…", "path": "a/b.jpg", "size": 1, "mtime": "…|null", "kind": "photo",
                            "damaged_bytes": 0}], "next_cursor": "…|null"}
GET /api/agents            {"items": [agents as above]}    PATCH /api/agents/{id} {"name"}    DELETE /api/agents/{id}
```
`progress` is null unless `reading`; `waiting` = wanted, but the agent or the disc is away. `new` = seen, never read (not in the
history). `last_error`: `no_medium`, `drive_error`, `disk_full`, `index_failed`. Drives without a readable disc carry
their own state (`encrypted`, `unsupported`).

## Files

```
Cargo.toml, Cargo.lock, rust-toolchain.toml, deny.toml, scripts/cargo.sh
apps/ripper/CLAUDE.md
apps/ripper/core/src/{lib,map,drive,recover,info,iso9660,udf,index}.rs  core/src/drive/{fake,linux}.rs
apps/ripper/agent/src/{main,agent,client,config}.rs      binary immascan-ripper: pair, run, index
apps/ripper/vmtest/                                      QEMU harness (outside the gate)
apps/api/src/immascan_api/{agents,discs,disc_store,disc_files}.py, migrations/versions/0017_discs.py
apps/web/src/app/[locale]/(app)/discs/page.tsx, .../settings/disc-readers/page.tsx
apps/web/src/components/{disc-drive,disc-card,disc-files,disc-readers}.tsx, src/lib/discs.ts
docker/Dockerfile.ripper; edits: docker/Dockerfile, docker-bake.hcl, deploy/, compose.dev.yaml, release.yml
```

---

### t01: Sector map and recovery engine

**Files:** the Cargo workspace files, `scripts/cargo.sh`, `core/src/{lib,map,drive,recover}.rs`, `drive/fake.rs`,
`CLAUDE.md` (gate key), `apps/ripper/CLAUDE.md`.

**Interfaces — produces:**
```rust
pub enum State { Unread, Skipped, Bad, Good }
impl SectorMap { fn new(sectors: u64) -> Self; fn mark(&mut self, lba: u64, count: u64, s: State);
  fn next(&self, from: u64, s: State) -> Option<Range<u64>>; fn count(&self, s: State) -> u64;
  fn retry(&mut self); /* Bad -> Skipped */ }
pub enum ReadError { Medium, NoMedium, Changed, Device(String) }
pub trait Drive { fn read(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError>;
  fn set_slow(&mut self, slow: bool); }
pub trait Sink { fn good(&mut self, lba: u64, data: &[u8]) -> Result<(), SinkError>;
  fn mark(&mut self, ranges: &[(u64, u64, State)]) -> Result<(), SinkError>;
  fn progress(&mut self, p: Progress) -> Control; /* Continue | Stop */ }
pub fn recover(d: &mut dyn Drive, map: &mut SectorMap, sink: &mut dyn Sink) -> Outcome;
```

Passes: (1) forward over `Unread`, 32-sector reads collected into chunks of at most 2048 sectors; on an error mark
the block `Skipped` and jump ahead, 32 sectors doubling to 8192 while errors go on (jumped area `Skipped`), back
to 32 after a good read. (2) `Skipped` in 16-sector reads (one DVD ECC block); a failure stays `Skipped`. (3) what is
left sector by sector at slow speed, backwards from each range's end, 3 tries, then `Bad`. `NoMedium`,
`Changed` and `Device` end the run at once and mark nothing.

- [ ] Failing tests with `FakeDrive { data, bad: ranges, flaky: {lba: fails_n_times}, eject_at }`:
  - `clean_disc_is_all_good_in_one_pass`: no single-sector reads issued, image equals data.
  - `scratch_leaves_only_the_bad_sectors`: bad 1000..1010 → `count(Bad) == 10`, all else good and equal.
  - `flaky_sector_is_recovered`: fails twice, then reads → good.
  - `stop_and_resume_reads_no_good_sector_twice`: stop after pass 1, rerun with the same map.
  - `retry_on_another_drive_fills_in`: second drive with other bad sectors, after `map.retry()`.
  - `eject_marks_nothing_bad`: `eject_at` 5000 → `Outcome::NoMedium`, `count(Bad) == 0`.
  - `mark_never_lowers_good`; `map_json_round_trip`; a map with gaps, overlaps or a wrong total is refused.
- [ ] Run `scripts/cargo.sh test`: fails; implement; passes.
- [ ] Add to the gate: `scripts/cargo.sh fmt --check && scripts/cargo.sh clippy --all-targets -- -D warnings &&
  scripts/cargo.sh test && scripts/cargo.sh deny check licenses`. Commit.

### t02: Linux drive and a virtual-drive test bench

**Files:** `core/src/drive/linux.rs`, `core/src/info.rs`, `apps/ripper/vmtest/{Dockerfile,run.sh,init}`.

**Interfaces — produces:** `linux::list() -> Vec<DriveId { id, model, dev }>` (from `/sys/class/block/sr*`; `id` is
stable: serial, else vendor+model+bus path), `LinuxDrive::open(&DriveId) -> io::Result<LinuxDrive>`,
`fn info(&mut self) -> Result<DiscInfo, ReadError>`, `fn state(&mut self) -> DriveState`.

SG_IO only, so no kernel read-ahead or retries: TEST UNIT READY, READ TOC, READ DISC INFORMATION, READ TRACK
INFORMATION, READ CAPACITY, READ(10), READ DISC STRUCTURE (copyright), SET CD SPEED. Open `O_RDWR|O_NONBLOCK`, else
`O_RDONLY|O_NONBLOCK`; a refused speed command is ignored. 60 s command timeout. Sense → `ReadError`:
NOT READY/3A → `NoMedium`; UNIT ATTENTION/28 → `Changed`; MEDIUM ERROR, ILLEGAL REQUEST/21, ABORTED COMMAND
→ `Medium`; host or driver status or timeout → `Device` after two in a row, first one → `Medium`.

- [ ] Unit tests: `sense_mapping` (a table of the lines above), and parsers for TOC, disc and track information on
  hand-made byte arrays: audio + data disc, two-session disc, DVD, short and garbage answers (error, no panic).
- [ ] `vmtest/run.sh`: a container with QEMU and a Debian kernel boots an initramfs holding the static binary, with a
  generated ISO on an IDE CD drive through `blkdebug` read errors. Asserts, as uid 10001 in group cdrom and
  with no capabilities: the image equals the ISO outside the injected sectors, exactly those are `bad`, an
  ejected drive gives `no_medium`. Prints `VMTEST PASS`.
- [ ] Record in `apps/ripper/CLAUDE.md` which commands work unprivileged; t06 sets the container's rights from it.
  Commit.

### t03: File systems and the index

**Files:** `core/src/{iso9660,udf,index}.rs`, `agent/src/main.rs` (`index` subcommand).

**Interfaces — consumes** `SectorMap`, `DiscInfo`; **produces** the index manifest, and
`pub fn index(img: &mut (impl Read + Seek), map: &SectorMap, info: &DiscInfo, out: &mut dyn FnMut(Entry)) -> Summary`.

ISO9660: the last session's descriptor first, then earlier ones; Joliet names over Rock Ridge over plain;
multi-extent files. UDF 1.02-2.60: anchors at 256, N, N-256; physical, sparable, virtual (VAT) and metadata
partitions; short, long and embedded allocation. UDF wins on a bridge disc unless ISO lists more files. A bad
directory sector loses that directory only (`warnings: ["directory_unreadable"]`). Limits: depth 64, 1,000,000 entries,
each directory visited once, extents clipped to the disc (rest counted as bad).

- [ ] Failing tests on images generated in the test container (genisoimage, xorriso; mkudffs filled inside the
  t02 VM, its small compressed results committed with a `SOURCES.md` line):
  - `joliet_turkish_names`: `Doğum günü/ŞÜKRÜ.JPG` comes back exactly.
  - `multisession_lists_both_sessions`; `udf_102_bridge`, `udf_150_vat`, `udf_201_sparable`, `udf_250_metadata`.
  - `every_file_hash_matches`: contents joined from the extents equal the source files.
  - `bad_sectors_become_file_ranges`: sector 2 of a file bad → `bad == [[4096, 2048]]`.
  - `directory_loop_ends`, `extent_past_the_end_is_clipped`, `truncated_image`, and 10,000 random byte flips on each
    image: no panic, ends within 5 s each.
- [ ] Implement, pass, commit.

### t04: Agents: pairing, keys, poll

**Files:** `agents.py`, `models.py`, `migrations/versions/0017_discs.py`, `main.py`, `tests/test_agents.py`.

**Interfaces — produces:** tables `agents(id, name, host, key_hash unique, builtin, version, created_at)`,
`discs(id, identity unique, label, media, info JSON, sector_bytes, sectors, good, bad, want, want_agent, want_drive,
run, state, last_error, last_read_at, indexed_at, created_at)`, `disc_files(id, disc_id FK cascade, path, size, mtime, kind,
extents JSON, bad JSON)`; `require_agent(request, db) -> Agent`; `app.state.agents: dict[str, Live]` (last poll, memory
only: a status is worth no SD card write). Online = polled within 15 s.

Pairing code: 8 characters from `23456789ABCDEFGHJKMNPQRSTVWXYZ`, one at a time, 10 minutes, single use, 5 wrong tries
kill it. Builtin agent: the app writes `data/ripper/key` (0600) at start if missing.

- [ ] Failing tests: `pair_then_poll`; `code_is_single_use`; `code_expires`; `five_wrong_codes_kill_it`;
  `revoked_agent_gets_401`; `key_only_as_hash_in_db_and_never_in_logs`; `public_address_refused` (allowed: private,
  loopback, 100.64.0.0/10); `old_protocol_gets_426_and_shows_outdated`; `session_cookie_does_not_open_agent_routes` and
  `agent_key_does_not_open_user_routes`; `poll_returns_want_for_this_agent_only`; `builtin_key_survives_restart`.
- [ ] Implement, pass, full API suite once (migration), commit.

### t05: Discs: image, map, reading control

**Files:** `disc_store.py`, `discs.py`, `tests/test_discs.py`.

**Interfaces — produces:** `disc_store.write(data, disc_id, lba, body) -> None`, `disc_store.mark(...)`,
`disc_store.load_map(data, disc_id) -> SectorMap`, `disc_store.strip(map, 200) -> list[str]`; files under
`data/discs/<id>/`: `image.bin` (sparse), `map.json`, `info.json`. One lock per disc. Order per chunk: pwrite, fsync, map to
`map.json.part`, fsync, rename. `finish` and `stop` clear `want` and queue the `disc_index` job (t07).
Free-space rule: a read starts only if free ≥ unread bytes + 1 GiB; each chunk needs 512 MiB free.

- [ ] Failing tests: `chunk_then_map_good`; `wrong_sha_or_size_or_range_refused`; `good_is_never_lowered`;
  `resume_after_restart_returns_the_same_map`; `crash_between_image_and_map_leaves_range_unread`;
  `same_disc_on_another_agent_is_one_record`; `check_ranges_are_good_and_not_zero`;
  `mismatch_makes_a_second_record_and_leaves_the_first_image_unchanged`; `disk_full_stops_with_507_and_valid_map`;
  `read_refused_without_space`; `encrypted_disc_cannot_be_read`; `one_reader_per_disc`; `retry_resets_bad_only`;
  `delete_removes_record_files_and_folder` (409 `disc_busy` while it reads; the same disc read later is a new record); `chunk_for_a_disc_nobody_asked_for_is_refused`.
- [ ] Implement, pass, commit.

### t06: The agent, the sidecar image, packaging

**Files:** `agent/src/{agent,client,config,main}.rs`, `docker/Dockerfile.ripper`, `docker/Dockerfile` (binary at
`/app/bin/immascan-ripper`), `docker-bake.hcl`, `deploy/{compose.yaml,README.md}`, `compose.dev.yaml`,
`.github/workflows/release.yml`, a systemd user unit.

**Interfaces — consumes** the agent API and `recover`; **produces** `immascan-ripper pair URL CODE [--ca-cert F]`,
`immascan-ripper run` (config `$XDG_CONFIG_HOME/immascan-ripper/config.json`, 0600, or `IMMASCAN_URL` +
`IMMASCAN_RIPPER_KEY_FILE`).

One poll thread, one reader thread per drive. `Sink` over HTTP: retries with backoff 1-30 s while the server is
away; asks for the map again after any lost answer; a changed `want` stops the run within one read. Checks the
server's `check` ranges before the first write to an existing image. Compose service `ripper` (profile `ripper`):
`devices: ["${IMMASCAN_OPTICAL_DRIVE:-/dev/sr0}:/dev/sr0"]`, `group_add: ["${IMMASCAN_CDROM_GID:-24}"]`, `./data/ripper:/key:ro`,
read-only root, no ports, `cap_drop: [ALL]` (plus only what t02 proved necessary).
Releases: image `immascan-ripper` (amd64, arm64) in all three workflow jobs, and static binaries as `.tar.gz` and `.deb`
on the GitHub release.

- [ ] Failing Rust tests against a small in-test HTTP server: `server_away_then_back_loses_nothing`,
  `stop_ends_the_run`, `check_mismatch_opens_a_new_disc`, `revoked_key_stops_reading_and_says_so`, `key_not_in_logs`.
- [ ] `scripts/tests/test_ripper_e2e.py` (outside the gate): the real API and the real binary with a file-backed fake
  drive; API killed and restarted mid-read; the final image equals the source.
- [ ] Build both images for amd64 and arm64; the arm64 binary runs `index` under qemu. Commit.

### t07: File list and downloads

**Files:** `disc_files.py`, `tests/test_disc_files.py`.

**Interfaces — consumes** the manifest; **produces** `HANDLERS["disc_index"]` (payload `{disc_id}`; replaces the disc's rows
in one transaction, guarded by `jobs.owns`), and the files, zip and image routes.

Kind by extension: photo `jpg jpeg jpe png tif tiff bmp gif`, video
`vob mpg mpeg m2v dat avi mov mp4 m4v 3gp mts m2ts wmv asf vro mkv`, else other. Zip: stdlib `zipfile`, stored, streamed;
bad ranges are zeros; `_damaged.txt` lists damaged files. Entry names: no empty, `.` or `..` parts, no drive letters or
control characters, duplicates get ` (2)`.

- [ ] Failing tests: `index_job_fills_the_table`; `reindex_replaces`; `binary_missing_or_failing_fails_the_job_with_a_code`;
  `zip_opens_and_bytes_match`; `zip_names_are_safe` (`../../etc/passwd`, `/abs`, `C:\x`, `a\nb`, twice the same);
  `file_larger_than_4_gib_header` (Zip64, sparse image); `download_holds_no_file_in_memory` (tracemalloc < 16 MiB for
  200 MiB); `disc_never_read_gives_409_not_read`; `content_disposition_is_attachment_and_nosniff`.
- [ ] Implement, pass, commit.

### t08: Disc page, Disc readers settings, docs

**Files:** the web files above, `messages/{en,tr}.json`, navigation, `lib/errors.ts`, `e2e/discs.spec.ts`, README, CHANGELOG,
CLAUDE.md files, `docs/DECISIONS.md`.

Follows the approved mock-up (copied to `mock-disc.html` in this folder), with the amendments: no Extract or
Pause, no import panel or thumbnails (m36); the file list shows name, size, kind and whole / partly recovered,
filters by kind, "Load more". Poll `/api/discs` every 1 s while something reads, 5 s otherwise. The strip has a text
equivalent ("99.6 % read, 3 damaged areas"). Delete disc and Remove computer ask first.

Navigation (user 2026-12-23): `/discs/` always shows the drives, then "Read discs", every disc read so far with its
state, also when it is not in a drive. A disc opens at `/discs/?id=…` (query id, as People does) with a "← All discs"
link; the browser's Back works; leaving never stops a read, which the list and the drive show live. Never
read discs are not in the list. "Delete disc" removes image, map, file list and record in one step (user 2026-12-23).

- [ ] `bun test` for `lib/discs.ts`: `remainingTime` (null without speed), `stripLabel`, `driveAction(drive, disc)` → `read`,
  `resume`, `retry`, `stop`, `none` for each state.
- [ ] Playwright: seeded agent and discs, open a disc and go back by link and by browser Back while it reads,
  the history without a drive, read → stop → retry, files list, pairing dialog, axe in both schemes, no
  horizontal scroll at 390 px, EN and TR.
- [ ] Run the whole path once with the sidecar on the VM bench or a real drive; record what was and was not
  tested on real hardware in the release notes. Commit.

## Not in m35

Photo import, thumbnails, carving (m36); video, VCD tracks, DVD-VR (m37); windows, tray, Windows (m38); macOS,
signing (m39); eject button, agent auto-update.
