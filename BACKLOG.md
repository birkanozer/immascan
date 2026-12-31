# Backlog

## Incoming
<!-- The user adds anything here, in any form. Claude empties it at every triage. -->

## Milestones

### m31-orientation-auto — both orientation models in the image, a benchmark picks one · status: shipped v1.24.0 (lab-immascan picked v2: 9.8 vs 400 ms); open: the user look below
- [x] both models required in the image; 10 public-domain/CC0 benchmark photos shipped with SOURCES.md
- [x] benchmark job at first start (v2 under 1 s per photo, else v1), re-run from Settings; choice auto/v1/v2 sticks; `IMMASCAN_ORIENTATION` wins
- [x] Settings > General "Orientation model" block (EN/TR, help tooltip); photos already cut keep their rotation
- [ ] user look at milestone exit: the numbers on the user's own hardware (and a Pi 5)

### m25-restore-presets — distinct presets and Pi speed · status: shipped v1.21.0; open: the user sign-off items below
- [x] Review tools: the user signed off the m24 tool row (existing tabs with icons) on 2026-12-18; the design's Tone / Local contrast / Strength / Advanced row is not built
- [x] preset strip thumbnails: dropped (user 2026-12-18: not needed)
- [ ] user test pending (user 2026-12-18: will test and report): Strong colour cast now also takes a scene's own tint, and Dark's milder lift on the real dark scans (numbers in reports/20261217_0727_presets; no contact sheets were made unattended); whether automatic restoration should pick Dark for dark prints again (still Faded colour, user 2026-12-14)

### m39-ripper-macos — macOS agent, code signing last · status: designed

## Fixes
- Browser download (m42), left out: videos (an original that keeps something the user took back needs a yes, which today lives on the `exports` row); the prepared files of a photo that is deleted meanwhile stay until the 6-hour sweep.
- Scanner connection line (m41), rare cases: with two eSCL ways, the JPEG-only one first, the Scan page warns that a TIFF/PNG scan will not start although it does; Epson Scan 2 may list a configured network scanner that is switched off, and the page would then call it connected (check with a device).
- Real optical drive trial of m35: done with one drive (Slimtype DS8A4S, USB) and one damaged Video CD. Still open, when the user has more discs: a healthy disc, a multi-session CD, an open CD, a DVD; then correct the sense-code handling and the two empty end sectors of track-at-once CDs. How to read the result: `apps/ripper/CLAUDE.md`, `docker compose logs -t ripper`.
- Disc reader: a drive let the Form 2 padding of sectors 0-15 through a normal read (2026-12-23, handled at the start of data tracks). Open: whether a drive does the same with Form 2 sectors that have content, elsewhere on the disc; they would count as good, cut to 2048 bytes.
- Disc reader, small leftovers from the m35 reviews: a pause of 3 s or more in the last pass repeats the second pass (slow on weak Wi-Fi); a second drive that reports another layout makes a second record; a Video CD that is recognised late ends as "disc not in the drive" on the page (the reason is only in the log), and if the app restarts between that report and Read, unread video tracks can show as good; two drives of the same model that report the same serial number are not told apart.
- Disc photos, small leftovers from the m36 reviews:
  - Photos found without a file name: two rare cases take the thumbnail for a photo of its own (a thumbnail exactly at a sector's start after a lost APP13 marker; one of 200 px or more whose own start mark is lost too).
  - With a worker container (`IMMASCAN_DISPATCH=worker`) nothing sweeps the import folders of discs at start; the next import of the disc does.
  - The better copy of a damaged photo that the user deleted comes back as new (it has another hash).
  - Two discs with differently damaged copies of a photo give two photos; a whole copy completes one, the other stays partly recovered.
  - `discs.mismatch` starts a read of a disc that is being imported, and Retry on the Jobs page reopens a failed import outside `disc_store.lock`. No harm found; close both when the disc routes are next touched.
  - Stop during the import of a video takes effect only after its probe, tags and first poster (up to 7 minutes for a hostile file): `video_tools.run` has no way to be asked. A probe reads through zeros at 70 MB/s here, so a DVD title that lost its first GB may time out on a Pi; let `PROBE_SECONDS` grow with the size.
  - Disc page: the tiles and chips above the file list count files, so a DVD title of five VOBs counts as five while the import counts it as one video. Count per video there too.
  - An export target that is edited while a job sends to it: the job goes on to the old place, and what it sends from then on is noted as sent to the new one, so a later retry may take a wrong file for its own.
- Tests that kill the API (`test_read_survives_a_killed_server`, the ripper's VM bench) leave its forkserver children running: end them in the tests, and check whether production does the same.
- Disc reader for Windows, trial with a real drive on a real Windows computer. Not covered by the runner and Wine: SmartScreen; error codes of a real drive on a scratched disc and what USB adapters ask of the buffer (`probe*` tests in `core/src/drive/windows.rs`); sleep during a read, also with Modern Standby (a USB drive may be back up to 30 s late); the tray menu by keyboard; a screen reader, high contrast, a scaling change while the window is open; notifications; the icon after Explorer restarts; "Open the Disc page"; an update during a read; Remote Desktop; pairing by command line with `--ca-cert` while the program runs.
- Disc reader for Windows, signed release: the user wants it later. The place in the build is marked at the top of `agent/packaging/windows.nsi`; then the SmartScreen and Smart App Control notes in `deploy/README.md` go. Compare the ways with the signing of m39.
- Disc reader for Windows, known gaps: a drive without a drive letter is not found; Windows on Arm is untried; the window has no field for a certificate of one's own authority (command line only).
- Disc reader on Linux: control characters inside a drive's vendor, model or serial number (`identify` in `core/src/drive/linux.rs`; only the ends are trimmed) reach the log and the server; the Windows part drops them. Do the same with the next change there.
- Export of videos: the preparation of one (minutes for a large file) holds the turn of low-memory mode, so a login waits up to 50 s for it, and with one worker a scan waits for the upload too. It cannot be stopped. Give the turn back between its steps if it bothers.
- Photos on discs in formats ImmaScan does not import (HEIC, camera RAW) are listed as other files: the delete offer counts them, but does not say that they are photos. Name them there, or import them (see HEIC under Later).
- Gallery bulk move (user 2026-12-23): select several photos in the Gallery and move them to another album in one step (`AlbumMove` already takes many ids; exported photos stay where they are).
<!-- bugs and small changes that are not worth a milestone; each ships as a fix -->
- Videos, leftovers from the last m37 review: a file made of nothing but camcorder date marks takes minutes to check (4 GB: about 12); a first name of two letters ("Su Yılmaz") is not searched on its own when names are left out.
- Video CDs (m40), a small leftover: a film that was imported with an unread part at its very start or end is not completed in place by a better read, because its first sector or length changes; it is offered as a new video, and the damaged one stays. Gaps inside the film are completed. `disc_photos.match_video` could take the track's name as the proof.
- Video CDs (m40), for a disc that is badly worn: read each film sector three times and take the bytes that two reads agree on. Measured on one real, damaged disc: about a third fewer wrong bytes (40 % with five reads), the rest is wrong every time; reading takes many times longer. Only as something the user starts.
- Video CDs, leftovers from the m40 reviews: telling whether an old image has content in a film track reads up to 700 MB inside the request and the disc's lock; `edge` in `core/src/film.rs` can miss a gap at the very start of a film; a drive that answers "medium error" for every film sector runs for hours (Stop works).

## Later
- DVD recorder discs in "VR mode" (DVD-VR): one video for each recording instead of the whole file. When a disc to try turns up.
- Phone shots and other scans (was m29; user 2026-12-17: moved to Later, wants to think it over): perspective (keystone) correction, glare handling, HEIC (only with a permissively licensed decoder) and EXIF orientation; multi-page TIFF/PDF, very large files, original EXIF date as a date hint
- Desktop app (user 2026-12-15, maybe): plug-and-play installers for Windows, Linux and macOS built with Tauri (system webview, not Electron; small and light on RAM), reusing the Next.js UI with the Python API packaged as a sidecar (PyInstaller). Optional parts that download today (InsightFace weights, place packs, map regions, Epson files) may keep downloading in this version; the goal is install-and-run. Open points: USB scanning outside Linux needs WIA/TWAIN (Windows) and ImageCaptureCore (macOS), so a first version may ship eSCL Wi-Fi scanning and import only; exiftool stays a separate file next to the app (GPL, subprocess only); code signing (Apple developer account and notarization, a Windows certificate). The Docker image stays the server and Raspberry Pi install. Revisits the container-only decision.
- Real Pi hardware (optional): simulated 2026-12-19 with calibrated CPU quotas and RAM caps for Pi 5, Pi 4B, Pi 3B+ and Zero 2 W (reports/20261219_1507_pi-sim/); the arm64 core and model-runner images pass their smoke tests under qemu. A real board would settle Pi 5's v1/v2 pick. A real Zero 2 W would confirm the low-memory mode (v1.28.0, simulated in 320 MB; reports/20261223_0534_m34-zero2w-sim/).
- Faces: buffalo_s uses buffalo_l's 0.35 match cut-off; tune it on real photos (needs the user's photos).
- Export: verification against real SMB, FTPS (vsftpd/ProFTPD) and Immich servers.
- Multi-user support.
- Google Photos export (append-only scope; OAuth verification hassle for self-hosters).
- iCloud export (experimental, unofficial pyicloud upload).

- Printed border dates (m30): measured on synthetic prints only; check hint rate and wrong hints on the user's real lab prints and the time per photo on a Pi 5; options seen in the spike: a Latin recognition model for Turkish place text (İ, Ş, Ğ), camera date imprints inside the picture (orange seven-segment digits), scans of print backs (lab stamps), text on black borders, a backfill job for photos cut before m30.

## Debate
