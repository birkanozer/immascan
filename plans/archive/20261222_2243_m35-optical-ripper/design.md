# m35-optical-ripper — design

Status: approved by the user 2026-12-23 (brainstorm 2026-12-22/23). Amended 2026-12-23 while planning
(section below, approved by the user the same day); where the two differ, the amendments win.

## Amendments after the approval (2026-12-23, found while planning)

What the user notices:

- A1 **The first release is split in two.** The approved m35 is 12+ tasks. m35 = read, recover, list and
  download the files; m36 = photos into ImmaScan (no split, bulk accept, exact-copy skip, carving,
  retry replaces partly recovered photos). Then m37 video, m38 Windows, m39 macOS.
- A2 **The pairing window and tray icon come with the Windows agent (m38).** In m35 a Linux computer pairs
  with one command (`immascan-ripper pair <address> <code>`). A static Linux binary has no window toolkit.
- A3 **No "Extract" button.** The file list is an index into the disc image (byte ranges), built by itself
  after every read or stop. Nothing is copied out, so a disc needs its size once on the server, not twice,
  and a retry improves the files at once. Until video support ships, videos stay in the kept image.
- A4 **One Stop button, no Pause:** a stopped read always continues where it was.
- A5 **Video CDs move to the video milestone (m37).** Their video tracks need raw 2352-byte sectors. m35
  reads the data track, and lists the video tracks as "not read yet"; the disc record carries the sector
  size, so m37 adds them without a migration of old images.

Under the hood:

- A6 Channel: plain HTTP polling, not a WebSocket. The server stores what it wants per disc (read, retry,
  nothing), the agent polls (1 s while reading, 5 s otherwise) and follows it. Restarts and lost
  connections need no special case, and neither side gets a new dependency.
- A7 Disc identity: hash of the TOC and the volume descriptors only. "The first 64 KiB that read" would
  change with every drive on a damaged disc. Before it adds to an existing image, the agent re-reads
  up to three good ranges the server picks; if they differ it is another disc and gets its own record.
- A8 TLS: no certificate pinned at pairing. The documented proxy (Caddy, internal CA) renews its
  certificates within days, so a pin would break the agent. http as the app itself, or https checked
  against the public roots or `--ca-cert FILE`.
- A9 The agent address check allows private ranges, loopback and 100.64.0.0/10 (Tailscale, which the
  user uses).
- A10 Encrypted (CSS) discs are detected from the DVD copyright structure and refused with a message.
- A12 (user 2026-12-23) Deleting a disc's image deletes the disc: image, map, file list and record go together.
  Without the image the map is worthless. Imported photos stay.
- A11 For m36, from reading the code: exports always re-encode today and write noon as the time of an
  exact date. Untouched disc photos need their own export path: original bytes, tags written in place,
  the original time kept unless the user changed the date, rotation as the EXIF orientation.

## Intent and why

The user has old home backup discs (CD-R, DVD±R) holding digital photos and home videos. Some are
damaged. They want what is on them in ImmaScan for albums, face recognition and metadata (EXIF/XMP),
the same as scanned prints, without converting anything. A plain copy fails on scratched or decaying
discs, so the reader has to recover as much as the drive can give and still show every photo and video
from the parts that read cleanly.

## Goals

- Read any data CD or DVD (CD-R/RW, DVD±R/RW, DVD-RAM if the drive reads it; single and dual layer),
  including home video DVDs (DVD-Video from camcorders and recorders, VCD/SVCD), on a drive attached to
  the ImmaScan server or to a Windows, Linux or macOS computer on the same LAN.
- Recover damaged discs: several passes over unreadable areas, resume after any interruption, retry
  later on another drive, and still deliver every file that is whole or partly readable.
- Hand the files to ImmaScan as they were on the disc; never re-encode picture or sound. A format that
  cannot hold the metadata is converted losslessly into one that can (see "Metadata out"). Photos go to
  Review without split; videos become a new media kind with people, dates, places and albums.
- One page in ImmaScan ("Disc") controls every drive of every paired computer and the server.

## Non-goals

- Commercial / CSS-encrypted DVD-Video, Blu-ray, audio CD ripping (CD-DA) — not home backups. Audio
  tracks on a mixed disc are listed as skipped. (Audio CD could come later; not asked.)
- Repairing the content of a damaged file (inpainting a photo, rebuilding a video stream). A partly
  read file is delivered as it is, with its damaged ranges known.
- Editing videos (trim, rotate, colour). Photos may get the existing automatic colour correction.
- Burning discs, disc catalogues, an archive: ImmaScan stays a staging area.

## Anti-goals (a failure even if it works)

- A stored disc original that changed by a byte, a lossy conversion, or a disc image silently treated as complete when sectors are
  missing.
- A desktop agent that opens a port, needs the internet, or can do more than read discs and send them
  to the one paired server.
- GPL code linked or copied into the agent or the app (licence: PolyForm Noncommercial 1.0.0).
- A Pi install that falls over because a DVD image filled its SD card.

## Constraints

- Single user, LAN only (as the whole app). Secrets never in git or logs; the agent's key is
  write-only on the server side (stored hashed) and kept in the OS keystore or a 0600 file on the agent.
- Licence: Rust crates must be permissive (MIT/Apache/BSD/Zlib). Raw drive access is written against
  each OS's own interface (Linux SG_IO, Windows SPTI, macOS IOKit), not libcdio (GPL). GPL tools
  (ffmpeg as Debian ships it, exiftool) only via subprocess, as today.
- Pi memory (see m34): nothing holds a whole image or video in memory; extraction and uploads stream.
- Public repo: no real disc images, photos or faces in git; test discs are synthetic images built by
  the tests themselves.
- Platform order (user): Linux and the server first, then Windows, macOS last (the user tests it on an
  M-series MacBook).

## Approaches considered

1. **Chosen: one Rust agent everywhere, data straight to the server.** The same binary runs on each
   computer (and as a small sidecar container on the server with the USB drive passed through). It
   connects out to ImmaScan, reports its drives, and does what the Disc page asks. Sectors stream to
   the server, which keeps the image and the sector map; extraction runs on the server as a job, by the
   same Rust code. Picked by the user ("1. seçim mantıklı") over:
2. The agent rips, recovers and extracts locally and uploads only files: needs 4-9 GB free on the
   computer and keeps state there; against the user's "the read can go straight to the server".
3. The drive exported over the network as a block device (NBD/iSCSI-like): read errors lose their
   detail on the way, and error detail is what recovery needs. Dropped.

## Design

### Parts

- `apps/ripper` (Rust workspace member, new): crate `ripper-core` (drive access per OS, sector map,
  recovery passes, ISO9660/Joliet/UDF readers, DVD-Video/VCD layout, JPEG/MPEG carving), binary
  `immascan-ripper` with two modes:
  - `agent`: long-running; pairs with a server, keeps one outbound connection, reads drives on command.
  - `extract <image> <map> <out>`: run by the core app's job worker on the server (the binary ships in
    the core image, amd64 and arm64).
- Server sidecar: image `immascan-ripper` (like `immascan-drivers`), the agent with the host's optical
  drive passed through (`devices: /dev/sr0`), optional compose service, off by default.
- Core app: pairing, the agent channel, disc/run storage, the Disc page, the extract job, the media
  import path without split, videos as a media kind.

### Pairing and channel

- Settings > Disc readers: "Add a computer" shows a one-time pairing code (valid 10 minutes). The user
  starts the agent on the computer with the server address and the code; the agent exchanges it for
  its own key (random 256 bit; the server stores its hash, names the agent after the computer's host
  name, editable). Revoke from the same page. The sidecar on the server is paired by a key file the app
  provisions in a shared volume (`*_FILE` pattern), no code needed.
- The agent holds one outbound WebSocket to `/api/agents/ws` (key in the header) for commands and
  status, and sends sector data over plain HTTP `PUT /api/discs/{run}/chunks/{lba}` (streamed, with a
  checksum). LAN only: the server rejects agents from non-private addresses the way scanner URLs are
  checked today. https if the server has it; the agent pins the server certificate it saw at pairing.
- The agent never accepts inbound connections.

### Reading and recovery (agent)

- Disc identity: fingerprint = hash of the TOC / disc structure + volume descriptor + first 64 KiB
  that read. Same fingerprint = same disc on any drive or computer.
- The server keeps per disc a sector map (ranges: unread, good, bad-after-pass-N) and the image as a
  sparse file. A range is good only after the server wrote and fsynced it and acknowledged; the agent
  asks the server for the next ranges to read, so a lost connection, a restart of either side or a
  disc moved to another drive continues where it stopped.
- Passes (ddrescue-like, our own code): 1) fast forward read in large blocks, skipping ahead on errors;
  2) the skipped areas in small blocks; 3) single sectors, a few retries, the drive's slowest speed,
  backwards when the drive allows; then stop. The user can "retry the bad parts" any time later, on
  any drive. Reading speed and retries are adjusted per drive; every pass has a stop button.
- Audio and unreadable-session tracks are reported, not read.

### Extraction (server job, Rust `extract`)

- Reads the image and map, never the drive. File systems: ISO9660 (+Joliet, Rock Ridge names), UDF
  1.02-2.60 (DVD, packet-written discs). Each file comes out with its byte ranges that fall on bad
  sectors (none = whole).
- When the file system is damaged or files are missing from it: carving over the unclaimed good
  ranges for JPEG (SOI..EOI), TIFF/RAW headers, MPEG-PS (pack headers), MPEG-TS, AVI/RIFF, MP4/MOV,
  giving "found_N" names with the disc's date if known.
- DVD-Video: VOBs are delivered as files as on the disc (one title = the VOB set, in order); VCD/SVCD:
  the `.DAT`/`.MPG` files.
- Partly damaged files are delivered as they are: a JPEG shows its readable top part, an MPEG plays
  around the damage; ImmaScan marks them "partly recovered".

### ImmaScan side

- Disc page (EN/TR): every drive of every online agent (computer name + drive model), its state (empty,
  disc in, reading pass N with progress, done), the disc (label, size, % good, bad map strip), buttons
  Read / Stop / Retry bad parts / Extract / Delete image. Discs seen before show their history.
- After extraction: a list of what came out (photos, videos, other files, each whole / partly
  recovered / carved), with "Import" into an album. Other files (documents) are listed only.
- Photos: a new import path "already digital" that skips split, keeps the original file unchanged,
  reads its EXIF (date, camera, GPS, orientation) as suggestions in Review, and applies the album's
  automatic colour correction setting (off by default for this path).
- Videos (new media kind): stored unchanged; Review shows a poster frame and a frame strip; people,
  dates, places and albums as for photos; existing metadata (container dates, camera) as suggestions.
  Face recognition samples frames (e.g. one per 2 s plus scene changes), finds faces with the
  existing detectors, clusters them per video, matches them to people and offers the important ones
  (most screen time) for tagging. On a Pi this runs slowly or can be switched off; not required there.
  Frames are decoded with ffmpeg via subprocess (GPL build, subprocess only).
- Metadata out: all of it goes inside the exported file. JPEG, MP4, MOV: written in place by exiftool,
  image/stream data untouched. Formats that cannot hold it: videos (VOB/MPG/DAT/AVI) are remuxed with
  stream copy into MP4, photos (BMP/GIF/PCX and similar) become PNG. A stream MP4 cannot hold falls
  back to MKV + XMP sidecar, the only sidecar case. The file from the disc stays on the server until
  the export is confirmed. NOT VERIFIED yet (spike before planning m36): which real DVD/VCD/AVI
  streams (AC-3, MP2, LPCM, DivX, DV, MJPEG) go into MP4 by stream copy, and that exiftool's tags in
  them are read back by Immich. A colour-corrected photo is necessarily a new JPEG.
- Storage: the image lives under the data dir until the user deletes it or the run's files are
  imported and confirmed (then it is deleted; the map and fingerprint stay so a later retry knows the
  disc). The Disc page shows the space used and refuses a new read when free space is below the disc's
  size plus a margin.

### The agent's own UI (approved 2026-12-23)

Almost none: everything happens on the server's Disc page. On a computer the agent shows (1) a
pairing window once (server address + pairing code, Connect), then (2) a tray / menu-bar icon whose
colour gives the state (grey not connected, green ready, blue reading, orange done with bad sectors)
and whose menu has: open the Disc page, pause reading, the drives, start with the computer, unpair,
quit; a small notification when a read ends or a disc is ejected. On the server (sidecar) no window.
The Disc page is shown to the user as a mock-up before it is built (user 2026-12-23).

### Packaging

- Linux: a static binary (musl) + a systemd user unit, `.deb` and a tarball; the server sidecar image.
- Windows: a signed-if-possible `.msi`/zip with the agent as a background task (tray icon optional);
  raw access via SPTI needs administrator rights or the drive's access rights — the installer handles it.
- macOS: last; a notarised app or a Homebrew-style binary; raw access via IOKit (the user tests on
  an M-series MacBook).

### Milestone split (each its own release; A1)

1. m35-optical-ripper: `ripper-core`, Linux agent + server sidecar, pairing, channel, sector map, recovery
   passes, ISO9660/UDF index, Disc page, file and image download.
2. m36-disc-photos: photos import without split, EXIF suggestions, bulk accept, exact copies skipped,
   original-bytes export, carving, retry replaces partly recovered photos.
3. m37-video: videos as a media kind (storage, poster/frames, metadata suggestions, lossless remux,
   export), VCD/SVCD tracks, DVD-VR, face recognition on video frames.
4. m38-ripper-windows: Windows agent, pairing window, tray icon, installer; the same window for Linux.
5. m39-ripper-macos: macOS agent (user test on the MacBook). Code signing last.

## Decided by the user

- All CDs and DVDs; at least show photos and videos from the clean parts.
- Home backups of digital photos and videos; ImmaScan for albums, faces and EXIF only.
- Photos: maybe some colour correction. Videos: face recognition and metadata matter most.
- Existing EXIF is offered as suggestions.
- Video face recognition on a Pi: nice to have, not required.
- All three platforms, macOS last.
- Desktop agents managed from the server's page; the read may go straight to the server.
- Approach 1 (one Rust agent, data straight to the server).
- Resume after a disconnect or unreadable areas must work.
- Bulk accept: a disc's photos can be accepted in one go (EXIF date/place/camera taken, straight to
  Ready); faces and people are fixed afterwards. (User 2026-12-23.)
- All metadata goes into the file. (User 2026-12-23: "all data should go into the EXIF".)
- Formats that cannot hold the metadata are converted losslessly into one that can (user 2026-12-23;
  replaces the earlier "formats stay as they are" for those files). How, my calls: videos (VOB/MPG/DAT/AVI) are remuxed with
  stream copy (no re-encode) into MP4, which exiftool writes; photos in BMP/GIF/PCX and similar go to
  PNG. The disc's original file is kept on the server until the export is confirmed. DVD
  subtitle (VobSub) tracks that MP4 cannot carry are kept as a sidecar `.sub/.idx` or dropped with a
  note; timestamps of a damaged stream are repaired during the remux (still no re-encode); a title
  made of several VOBs becomes one MP4; a stream MP4 cannot hold (rare: LPCM in some cases) falls
  back to MKV + XMP sidecar, the only remaining sidecar case.
- Code signing (Apple Developer, Windows certificate): possible, but last; m38/m39 first ship unsigned with documented first-run steps.

## My calls (the user can override)

- Pairing by a one-time code; keys hashed on the server; LAN-only agents.
- Image kept until import is confirmed, then deleted; map and fingerprint kept.
- Video preview by poster frame and frame strip; in-browser playback only when the browser can play
  the original (an on-demand low-res proxy is a later option, not in m37).
- "Already digital" photos: colour correction off by default, per album setting.
- Audio CD and commercial DVDs out of scope.
- Exact copies (same file hash) across incremental backup discs are skipped at import and counted
  ("312 already in ImmaScan"); near-duplicates keep today's duplicate chip.
- A DVD-Video title is one video item, exported as one MP4. DVD-VR (`VR_MOVIE.VRO` from
  recorders/DVD-RAM) is in scope: split per recording from the disc's own index, no re-encode.
- The image is kept while any imported file from it is partly recovered (the user can still delete it);
  a later retry that recovers more replaces that file's bytes in place, keeping its tags, as long as it
  is not exported yet, else it offers the more complete file as a new version.
- Agent downloads: release assets (GitHub, the repo is public), linked from
  Settings > Disc readers; no automatic updates (the agent only reads discs); the channel starts with a
  protocol version and the server refuses an incompatible agent with an "update the agent" state.
- Until m37 ships, videos stay listed and downloadable from the kept image (A3); m35 may ship alone.
- Other (non-media) files and the image (while kept) can be downloaded from the Disc page (zip stream).

## Left to the builder

- Crate choices (permissive only), the WebSocket library, chunk size, pass block sizes and retry
  counts, carving signatures beyond the list, the exact Disc page layout (mock-up for the user first),
  frame sampling rate and clustering method, how the extract job reports progress.
