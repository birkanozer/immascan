# m40-video-cd: films on Video CDs

Status: plan, 2026-12-24. Base: `dev` after v1.31.0 (m37). One small release, 7 tasks. Replaces the outline "Release 2" of the m37 plan; where they differ, this one holds.

## Goal

A Video CD or Super Video CD in a disc reader gives its films: each film track becomes one video, with its gaps, in the same import, faces, export and
"may I throw the disc away" as every other video. Discs read by v1.27-v1.31 get their films by reading them once more.

**Out, each with its reason**
- DVD-VR (`VIDEO_RM`, `.VRO`): not cheap. No public specification, known readers are GPL, no disc to try, and splitting needs a read through all 4.7 GB at each
  index. Such a disc keeps working as today: the recordings come in as one video. Stays in BACKLOG until somebody has a disc.
- Stills and short clips inside the data track (`/SEGMENT`), menus, entry points as chapters, karaoke sound tracks, audio CDs, CD-i.
- Better picture by reading a sector several times: decided by t00, see "Read errors".

## Measured on the user's disc (raw copy, 2352 bytes a sector; words and numbers only)

State of the copy at 14:52, while its last pass over the gaps was still running (`raw.map` has the current state).

| What | Result |
|---|---|
| Disc | marker in sector 150 readable; one film with one clock from start to end (the table of contents was not in the copy); no check sums in its film sectors |
| Film | MPEG-1, 352x288, 25 pictures a second, sound MP2 44.1 kHz stereo; from sector 779 to 110,687 = **24.4 minutes** |
| Sectors read | **98.8 %**; missing are 18 seconds in all, in short pieces |
| Read without an error, but with wrong bytes | about 1 % of the sectors have a wrong start code; at the start of the disc 5 % have a wrong header byte, in the outer third none |
| Pictures that decode | 34,900 of about 36,600 (**95 %**); many visible faults in the first ten minutes, few after that except around minutes 14 and 22 (counted when 98.4 % was read) |
| ffmpeg 7.1.6, our build, `-f mpeg` on the 2324 bytes | reads it as it is, 250 MB; no other demuxer needed |
| `video_tools.probe` of m37 on it | wrong: 4 sound streams for 1, plan "original". From the first sector of the track even "no video" |
| Copy into MP4 or MOV | **fails**, also with time stamps put right. Sound alone works, the picture does not; the reason is not found yet |
| `to_look` of m37 (poster, ten pictures, faces) | fails for the same reason: today this film would come in without any picture |
| The picture copied into MPEG-TS instead (`setts` puts the times right) | works: 24 minutes, pictures at every place tried (88 to 93 of 100) |
| Streams that do not exist | at most 54 packets each; the real ones have 35,600 and 54,000 |

So we get a `.mpg` of this film that ffmpeg plays to its end (nobody has watched it). An MP4 of it is open; a film from a healthy disc has none of these faults (t06 proves it on a generated one).

## Decisions

1. **What is stored: the 2324 bytes of content, not the raw 2352.** They are the MPEG program stream itself: a film is one run of bytes, a download is an
   ordinary `.mpg`, and ffmpeg's `mpeg` demuxer, `video_tools.demuxer`, import, hash, copies, export and gaps work as for a VOB. Raw sectors would need a flag in every
   reader of the image and would leave the app as a file (`RIFF CDXA`) that few programs take. Lost: sync, address, subheader, 4 bytes of check sum. The reader uses
   the first three before it sends; this disc has no check sums.
2. **Where: behind the image, in the same sparse file.** `image.bin` stays 2048 bytes a sector; with films the sector `lba` of a film track also has its content at
   `sectors * 2048 + lba * 2324`. Extents stay `(offset in image.bin, length)`, so `disc_files`, `disc_photos`, zip and hash need no change and no column. No migration.
   The download of the whole image ends at `sectors * 2048`, so it stays a clean ISO.
3. **One map.** `map.json` is unchanged: one state per sector. For a film sector "good" means that its 2324 bytes are stored, once `info.films` is true.
4. **`info.films` (bool, default false) in the disc's record and `info.json`** says whether the film sectors of this image are real. Old records do not have it: there
   these sectors are zeros marked good. The one exception to "good never changes": when a reader that can send films starts on such a disc, `_begin` sets the film
   tracks to unread, saves the map, then sets the flag (a crash between leaves a map that claims too little). They held no data.
5. **Protocol stays 1; both sides say what they can.** The reader's poll has `films: true`; the answer to `GET …/map` has `films: true` when the disc wants them.
   | Reader | Server | What happens |
   |---|---|---|
   | new | new | films |
   | old (e.g. the Windows program of v1.29) | new | disc without films: as today, zeros and "good". Disc that has or wants films: zeros for film tracks are answered with 204 and dropped, the disc stays "stopped". The page says: update the disc reader |
   | new | old | no `films` in the map answer: as today |
6. **Films are listed by track, not by the directory.** Name `video-cd/track_02.mpg`, always, whether or not the file system reads: a later retry must not rename
   them. Entries of the directory that begin in a film track (`MPEGAV/AVSEQ01.DAT`) are left out; the date of such an entry becomes the film's date. One track is one
   video, whatever its entry points.
7. **A film starts at its first sector with an MPEG sequence header and ends at its last sector with content.** The empty sectors around it go, and ffmpeg does not have to
   guess the format from damaged ones: from the first sector of the track it called this disc's film "no video" (0 x 0), from any sequence header on it was right.
8. **Which tracks are films:** as today by the marker in sector 150. New, for when that sector does not read: a data track after the first counts too when three of up to
   nine sectors spread over it are Mode 2 Form 2 and begin with an MPEG pack header.
9. **Order: files first, then films,** in each of the three passes. Photos do not wait for films, and a stop in between keeps them.
10. **ffmpeg: no new build and no new demuxer.** `video_tools` changes for films with read errors (next section).
11. **Export as every other video:** MP4 when its packets can be proved equal, else the `.mpg` as read with its `.xmp` file (rule of m37). For the user's disc that means `.mpg`.

### Read errors

A Form 2 sector has no error correction of its own, and a drive hands it out **with wrong bytes and without an error**. On this disc that is the main damage. So:
- A film sector is good when the drive answers with all its bytes, the sync pattern is right and at most one byte of the address is wrong (that is a flipped byte, not another
  sector). Mode, form and subheader are not asked for: on a film track they are read errors too. The strict check of `MmcDrive::form` stays for the data track.
- Wrong bytes in the stream's own headers make streams that do not exist, some with a plausible sample rate. `video_tools`: of an `mpeg` file a stream with less than 1 % of the
  packets of the largest one of its kind is none; the real ones are mapped by stream id (`i:0x1e0`) in `probe`, `remux` and the comparison. Today: `0:V:0` and `0:a?`.
- When the copy "to look" into MP4 fails for an `mpeg` file, it is made as MPEG-TS with `setts` (muxer and filter are in our build), for poster, strip and faces only.
- "Good" then says too much about the picture. The index looks at the pack start code of up to 10,000 sectors spread over a film; when more than 0.1 % are wrong,
  the disc gets the warning `film_errors`: "The film was read, but with errors: the picture may show faults." A disc with a warning is never offered for deletion
  (`finished` in `disc_photos.py`), so nothing is thrown away on a wrong word.
- **t00 decides about reading again.** If two reads of the same sector differ in their wrong bytes, "vote over three reads" is worth a task of its own, after this
  release (BACKLOG). It is not in this one: it can take hours on such a disc, and the film can be watched without it.

## Contracts

- `ripper-core`: `drive.rs`: `pub const FILM: usize = 2324;` `Drive::read_film(&mut self, lba: u64, buf: &mut [u8]) -> Result<(), ReadError>` (default: `Medium`).
- `recover.rs`: `pub struct Region { pub range: Range<u64>, pub unit: usize }`; `recover(d, map, regions: &[Region], sink)`. Each pass goes through the regions in their order;
  a chunk never crosses one. `Sink::good(lba, unit, data)`. Chunks at most 4 MiB: 2048 sectors of data, 1804 of film.
- `DiscInfo::regions(films: bool) -> Vec<Region>`; without films the film tracks are data as today (zeros).
- HTTP: `PUT /api/agent/discs/{id}/films/{lba}`: body a multiple of 2324, at most 4 MiB, `X-Sha256`; all sectors inside one `video_cd` track and `info.films`, else 422
  `chunk_invalid`. `PollIn.films: bool = False`, `MapOut.films: bool`.
- `disc_store.write(data, disc_id, sectors, lba, body, unit=SECTOR)`; `disc_store.film_at(sectors, lba)`; `SectorMap.forget(lba, count)`.
- `DiscOut.films`: `none`, `missing` (tracks there, not taken) or `taken`; `DriveOut.films: bool` (this reader can). `skipped_tracks` then counts sound tracks only.
- The indexer's arguments and manifest lines are unchanged; new warning code `film_errors`.

## Tasks

### t00 Spike with the drive and the disc · no code in the repo · about 30 min, needs `/dev/sr0` free
300 film sectors from three places, five reads each, READ CD with and without C2 pointers (byte 9: `F8`, `FA`), speed 4 and full, 26 sectors a command and 1.
Answers: do reads of one sector differ; are the C2 pointers true; is slow better; the largest command the adapter takes; does the drive refuse any film sector.
Result as a table in the ledger; it sets the 26 and the vote for BACKLOG.

### t01 Drive and engine · `core/src/{drive,recover,info}.rs`, `drive/{mmc,fake}.rs`
READ CD `BE 00 lba len F8`, 26 sectors at most (63.5 KB, under the 64 KB of USB adapters), halved like READ(10) with a limit of its own; sense codes and "it hung"
through the same `read_error`. `regions`, `read_film`, recognition by content (decision 8). The `Changed`, `NoMedium` and strike rules apply unchanged.
Tests: command bytes and unpacking; short answer; wrong sync; one and two wrong address bytes; wrong subheader accepted; adapter that takes 8 sectors; both units
in one disc: data bytes equal to today's; bad film sectors through the three passes; stop and resume in a film; chunk border at a region; tracks found without sector 150;
an ordinary mixed disc (data, sound) and a CD-XA data disc with two tracks are not films. Windows: the longer buffer (`windows.rs`), clippy for that target.

### t02 Channel and store · `agent/src/{agent,client,file_drive}.rs`, `disc_store.py`, `discs.py`, `agents.py`
Contracts above, `_begin` for old records, dropping an old reader's zeros, space needed counted with both units, image download cut at the ISO's end.
Tests: every row of the table in decision 5; an old image read again gets films and keeps every byte and state of its data track; crash between map and flag;
kill of the server inside a film, then resume; wrong length, wrong track, outside the disc: 422; full disk; `check_ranges` never takes a film track; download of the image has the
size and hash of before.

### t03 Index · `core/src/index.rs`, `disc_files.py`
Films from track, map and image (decisions 6, 7), gaps as `bad`, `film_errors`. At most the head of a film is read until its first sequence header.
Tests: whole; a gap at the start, in the middle, at the end; no sequence header at all (whole track, import says why); track without any good sector (listed, lost);
root directory unreadable: same names and bytes as with it; directory entries gone, their date kept; two films; `films` false: list equal to today's; no and 1 % wrong start codes.

### t04 Films with read errors · `video_tools.py`, `video_scan.py`, one new clip
First: why MP4 refuses the picture (30 minutes at most; if the cause is one wrong packet that can be named, export as MP4 stays possible, else `.mpg`).
Tests: clip `vcd.mpg` (generated, MPEG-1 352x288, MP2) with 0.1 % wrong bytes by a fixed seed, chosen so that today's `probe` finds more than two streams and `to_look`
fails: one picture, one sound; poster, strip and faces come; export as `.mpg` with sidecar; the clean clip goes out as MP4 with equal packets; the DVD clips give the same result as before; the damaged DVD clip too. SOURCES.md, `scripts/make_video_clips.sh`.

### t05 Web · `lib/discs.ts`, `disc-view.tsx`, `lib/video.ts`, `messages/{en,tr}.json`
- `missing` and the disc is in a drive that can: button "Read the films" (`/read`), text "This is a Video CD. Its films were not read yet; the other files stay as they are."
- `missing`, and that reader cannot: "Update the disc reader on {name} to read the films of this disc."
- `missing`, not in a drive: "Insert the disc again to read its films."
- `film_errors` text; `skippedTracks` for sound tracks only; format line "Video CD" by the name `track_NN.mpg`. Turkish for all. Unit tests of the states.

### t06 End to end, docs · `scripts/tests/test_ripper_e2e.py`, `vmtest/`, README, CHANGELOG, `apps/ripper/CLAUDE.md`, `docs/DECISIONS.md`, `deploy/README.md`, BACKLOG
- `FileDrive` (feature `test-drive`) takes a generated Video CD: `disc.img` and beside it the film sectors. Path: read → index → import → MP4 whose packets equal those of
  the clip; a gap; read again of an image made without films.
- QEMU: its IDE drive answers READ CD with 2352 bytes, but always "Mode 1" made from a 2048-byte image. So the bench proves the command, the sizes and the resume on a real
  kernel, not Form 2. Form 2 is proved by unit tests with recorded headers and by t07.
- Windows runner: its virtual drive refuses READ CD (measured in m38), so there only build and unit tests.

### t07 Trial with the user's disc · needs the drive, about 1 h, mostly waiting
1. Read as on the lab instance, whose record of the disc is from before films: "Read the films" appears, films come, the data track is unchanged.
2. Compare with the raw copy: same first and last sector, share of good sectors within 2 points, length of the film in minutes.
3. Import, poster, ten pictures, faces, export to a folder; the file plays to its end in ffmpeg. The user looks at it himself.
Reports have numbers and words only. Then delete `/data/stacks/trials/immascan-vcd`.

## What can run together, and how long

| Step | In parallel | About |
|---|---|---|
| 1 | t00, t01, t04 | 1 h 30 |
| 2 | t02, t03 (different files; t03 needs only `info.films` and the offsets) and t05 | 1 h |
| 3 | t06, review of core and store | 1 h |
| 4 | t07, fixes, gate, release | 1 h 30 |

Together about 5 h of clock time, an estimate from the last two milestones (m38, also on the reader, took about 10 h for 8 tasks; m37 7 h for 11). The largest unknown is the drive in t00 and t07.
At most two agents besides the tests; t01 is the one for the strongest model.

## Risks

- **Reading differs by drive.** One drive is known. A drive that refuses READ CD on film sectors: all of them become bad after three passes, which takes long. t01: when the first
  64 film sectors are refused with "illegal request", the film region ends at once as bad.
- **A healthy disc without the marker and without Form 2** is read as an ordinary data disc, as today.
- **macOS (m39):** nothing to write twice. `mmc.rs` is common and SCSITask takes any command; m39 checks the 64 KB answer.
- **Disk space:** a film needs its size in the image and again as a video until the disc is deleted, as with DVDs. A Video CD has at most about 800 MB.
- **The Windows program must be updated by hand** (its installer); until then the page says so.

## Questions for the user

1. The disc has to stay in the drive for about 1.5 h more in total (t00, t07). **Default: yes, it is in there now.**
2. DVD recorder discs (DVD-VR) stay out until there is one to try. **Default: yes.**
