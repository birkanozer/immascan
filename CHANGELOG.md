# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [v1.34.0] - 2026-12-31

### Added

- **Download in the browser:** the Export page can now give you the photos directly, without a target: choose "This computer (download)", up to 50 photos at once. One file comes as it is, more as one ZIP. The output format, JPEG quality, master and names options work as for an export. Downloaded photos stay "ready", so cleanup never removes them because of a download. Videos are not part of it yet.

### Fixed

- With no export target set up, the Export button was off without saying why.

## [v1.33.1] - 2026-12-31

### Fixed

- The images of v1.33.0 could not be built, because the download address of the MI-GAN model had changed. The model file is the same. Everything listed under v1.33.0 comes with this version.

## [v1.33.0] - 2026-12-31

### Added

- **Output format per album and per scan:** JPEG, TIFF or PNG (new). Set a default on the Albums page and change it for one scan on the Scan page. The Export page uses it by default and can still send everything in one format. Nothing chosen means JPEG, as before.
- **The scanner's connection in plain view:** the Scan page shows whether the scanner answers over USB or Wi-Fi right now, whether that gives a lossless file, and which better connection did not answer. Every finished scan and the recent scans say which way they went and whether it was a fallback.

### Changed

- With TIFF or PNG chosen, a scan no longer moves silently from USB (lossless) to a Wi-Fi connection that gives only JPEG: it stops and says why. Scanners that give only JPEG work as before.

### Fixed

- **USB scanners in Docker:** a scanner that was switched on or plugged in after the container had started was not found, so scans went over Wi-Fi. The README now passes the USB bus in another way. If your `compose.override.yaml` has `devices: ["/dev/bus/usb:/dev/bus/usb"]`, replace it with the lines under "USB scanners" in the README.
- A colour-corrected disc photo whose original is a TIFF with a description could not be exported as TIFF.

## [v1.32.2] - 2026-12-25

### Added

- Settings > Disc readers has a **Download the program** button: it opens the latest release on GitHub, with the disc reader for Windows and Linux.

## [v1.32.1] - 2026-12-25

### Changed

- The disc reader program for Windows has its own icon: a disc in the style of the ImmaScan icon, clear at small sizes too. The icon next to the clock still shows the state by its colour.

## [v1.32.0] - 2026-12-24

### Added

- **Films on Video CDs:** the disc reader reads them now, after the other files of the disc, and each film comes in as a video, with pictures, faces and export like the others. Super Video CDs should work the same way. A disc that an older version read without its films says so on the Disc page: put it in again and choose **Read the films**; what was read before stays. The disc reader program on a Windows or Linux computer has to be updated by hand for this.
- **Films with read errors:** old Video CDs often give wrong data that the drive does not notice. ImmaScan checks for it, says "The film was read, but with errors", and never suggests deleting such a disc. The film can still be looked through, searched for faces and exported.

### Changed

- A Video CD whose films were not read is no longer shown as complete, and the question before deleting it names them.
- The image of a Video CD is larger, because the films are in it: up to about 800 MB. The downloaded image file is the same as before and does not contain the films; they are downloaded from the file list.

### Fixed

- MPEG and DVD films with damaged time stamps: the pictures and faces could fail, and an exported MP4 could have the wrong length. Such a film is looked through anyway and leaves as the original file.
- MPEG and DVD films with read errors: sound tracks that do not exist were taken for real ones. They are left out now.

### Known limits

- Tested with one real, damaged Video CD and with generated ones. A Super Video CD was not tried at all, a healthy disc not on a real drive, and reading films with the Windows program not on any drive.
- A film with read errors usually leaves as `.mpg` with an `.xmp` file next to it, not as MP4. Where parts of a film could not be read, the times of its faces can be too early.
- Menus and still pictures of a Video CD are not read, and neither are single recordings on discs from a DVD recorder in "VR mode".

## [v1.31.0] - 2026-12-24

### Added

- **Videos from discs:** the films of a home video DVD and the video files of a disc (AVI, MPEG, MOV, MP4, WMV, AVCHD, the MOD and TOD files of camcorders, and others) come in together with its photos, after them. The files of one DVD title become one video. Exact copies are skipped, damaged videos come in as far as they were recovered, and a better read completes them. A checkbox leaves the videos out.
- **Review of a video:** ten pictures from it, a player where the browser can play the file, and date, place, description and people as for a photo.
- **Faces in videos:** each person found is shown once, with the time. Settings > General turns it on or off for new videos (off by default in low-memory mode); in Review you can start it for a single one. On a small computer it takes long: about half an hour for each hour of video on a Pi 4 (estimated).
- **Export of videos** as MP4 or MOV with the same picture and sound as on the disc, never recompressed, and with your date, place, description and people inside. What cannot be packed that way (WMV, for example) is sent as the original file with a small `.xmp` file next to it. A video that still holds a date, place or name you removed is not sent until you agree.

### Changed

- The app image has a small build of FFmpeg in it (LGPL, without network code) and is about 30 MB larger: 1.46 GB instead of 1.43 unpacked (amd64), 8 MB more to download. Its source code is attached to the release.
- Deleting a disc is suggested only when its videos are exported or deleted too, and it says how many other files on it (documents, music, unknown formats) are not in ImmaScan. A disc with `.dat` files that ImmaScan does not know, as on many game CDs, is never called finished, because such a file may be a film: look at it, then delete the disc yourself.

### Fixed

- Export: a date, place or name changed while a photo was being sent was lost for that export, yet the photo counted as exported, and automatic clean-up could remove it. It is sent again now.
- Export: an emoji in a description arrived as question marks, and a character that XML cannot hold made the export fail every time.
- Export: deleting a photo while it was being sent stopped the whole job.
- Export with names left out: names are found in their Turkish spellings too (İ, I, ı, i).

### Known limits

- Not imported yet: the films on Video CDs. Subtitles of a DVD are not exported.
- On a computer with 512 MB, a page can wait a minute or more while a long video is searched for faces or exported.
- Tested with generated videos only, not with discs from real camcorders and DVD recorders. Memory on a Raspberry Pi was simulated.

## [v1.30.0] - 2026-12-24

### Added

- **Photos from discs:** the photos of a CD or DVD come into ImmaScan from the Disc page. **Accept all** takes date, place and camera from the files and marks the photos Ready, for one disc or for all of them; **Review one by one** offers what the camera noted as a hint. Photos whose camera date looks wrong wait in Review. Each disc gets its own album, if you do not choose another.
- **Exact copies are skipped:** a photo that is already in ImmaScan, or was exported or deleted before, is not brought in again by the next disc. Deleted ones can be imported again on request.
- **Damaged photos** come in as far as they were recovered. A later try or another disc with the whole file completes them in place, with everything you entered. On discs whose directory is damaged, JPEG photos are also found without their file name.
- **Export of the original file:** a disc photo you did not correct is sent as the file it was, with the same picture data and the camera's tags, plus your date, place, people and keywords. The Export page can filter by album and shows long lists in part.
- An album option corrects the colours of its disc photos automatically (off by default).

### Changed

- **The CD and DVD reader of the server is on by default.** A drive in or on the server appears on the Disc page without any setting; without a drive the small `ripper` container waits. `COMPOSE_PROFILES=ripper` is no longer needed, `IMMASCAN_DISC_READER=0` turns it off. If your override sets `user:` for `immascan`, set the same for `ripper`, or the reader cannot sign in. **Rootless Docker:** set `IMMASCAN_DISC_READER=0` before you update; it cannot mount `/dev`, and the update would stop there.
- An export works in slices, so a scan or another job no longer waits until hundreds of photos are sent.
- Exports are faster: the program that writes the tags is started once, not for every photo (about a second less for a photo sent as it is, more on a small computer).
- Low-memory mode: large photos are corrected with less memory (colours and dust of a 24-megapixel photo: about 80 MB instead of 165), and faces are found and compared with 35 to 55 MB less, with the same results.

### Fixed

- Export: a retried photo kept the file name of its first attempt, even after its date or place was changed or removed, and could overwrite another photo that had taken the name meanwhile. This was so in earlier releases too.
- Export: a place name of more than about 100 characters cut the photo's number off the file name, and in a large export such a photo could overwrite another one. The place is shortened now, and a name that another photo has taken is never written over.
- Export to a folder: a photo counts as exported only when its name is safe on the disk too, not just its contents.
- Export page: when a send stopped as a whole, the page showed neither the reason nor a way to retry it.
- Gallery: thousands of photos froze the page. It shows 200 at a time now, with **Load more**.
- Disc page: files of which nothing could be read were counted as "partly recovered" (since v1.27.0). They have a count of their own now.
- **Disc reader for Windows:** a pasted pairing command that names a certificate (`--ca-cert`) is no longer turned into a plain `http://` pairing.
- Dust removal: a long scratch on a large photo took up to 8 GB of memory and could be left partly white. It is filled piece by piece now, with about 430 MB on a 32-megapixel photo, and looks better. Photos already corrected keep their picture until their settings change.

### Known limits

- Very large and some unusual files are not imported, but can be downloaded: see "Photos from a disc" in the README. Videos are not imported yet.
- When a date, place, caption or name of a disc photo is changed or removed, its metadata is written anew: the camera maker's private notes and small preview pictures are left out.
- Immich keeps the file name a photo had when it first arrived, also when a retry sends it under a new one.

## [v1.29.0] - 2026-12-24

### Added

- **Disc reader for Windows:** the drive of a Windows computer can read discs for ImmaScan too. The setup file (`immascan-ripper_<version>_windows_amd64_setup.exe`, 64-bit Windows 10 or later) installs the program for your user, without administrator rights. A small window takes the address and the pairing code; after that an icon next to the clock shows by its colour and in words whether the reader is ready, reading (with percent) or done, and tells you when a disc is finished, damaged or was taken out too early. Its menu opens the Disc page, pauses reading, unpairs the computer and switches off the start with the computer. Quitting, an update or a restart loses nothing: the read goes on where it was. English and Turkish, after the language of Windows. Set-up: `deploy/README.md`.

### Changed

- **Add a computer:** the dialog shows the address and the code as two fields for the Windows program, and the command for Linux below them.
- **Disc page:** says when reading is paused on a computer, and when a drive cannot be opened, what may be the reason on Windows and on Linux.

### Fixed

- Online place search: the one-second pause between two requests counts from the end of the last one, also when that one was slow.

### Known limits

- The Windows program is not signed yet: Windows warns before the setup starts ("More info", then "Run anyway"), and Smart App Control, where it is on, blocks it.
- It is tested on GitHub's Windows machine with a virtual DVD drive and under Wine, not yet with a real drive on a real Windows PC.

## [v1.28.0] - 2026-12-23

### Added

- **Low-memory mode**, so that ImmaScan runs on a Raspberry Pi Zero 2 W (512 MB). It turns itself on when the app may use 1024 MB or less (the machine's memory or the container's limit); `IMMASCAN_LOW_MEMORY=1` or `0` forces it, and Settings > Drivers & platform shows it. In the mode: orientation v1 without the first-start test, printed dates read only if you turn that on, larger dust defects filled with the simple method instead of MI-GAN, faces and dust searched on a smaller copy, jobs one by one, and logins (50 seconds at most), colour previews and drawn face boxes that wait for the running job.

### Changed

- A container with `mem_limit: 1g` or a 1 GB board now runs in low-memory mode. To keep every feature, give it more (1.5 GB) or set `IMMASCAN_LOW_MEMORY=0`; with 1 GB and the mode off, filling a large dust defect with MI-GAN reaches the limit and can fail.
- Splitting a page, measuring colours and finding dust need less than half the working memory on every machine, with the same result.

### Fixed

- **No contact with Microsoft:** ONNX Runtime, the library that runs the models, tried to reach Microsoft's telemetry server whenever a model was loaded. It is switched off now in the app and in the face recognition runner. With an older version, set `ORT_DISABLE_TELEMETRY=1` in the environment of both containers.
- "Accept → Review" no longer waits until the photos found first are rendered: the cut runs before other jobs.
- Review: a click on "To review" or "Ready" right after a photo's status changed was lost while the list was still loading. It now counts.
- **Disc reader:** a healthy Video CD no longer looks scratched. Its data track is filled up with sectors of another kind (Mode 2 Form 2) that a normal read refuses; they were taken for damage, skipped over and tried again and again. The reader now asks the drive what such a sector is: empty ones count as read, and one with content, which the image cannot hold, is marked as damaged once, without skipping ahead or trying again. Discs read before: "Try the damaged parts again" corrects them.
- **Disc reader:** a damaged Video CD is known again when its reading goes on or is retried. It was compared by its first sectors, which can read differently every time, and could be taken for another disc. Now only sectors behind that padding decide.

### Known limits

- The Zero 2 W was simulated on a PC (320 MB, no swap, A4 pages at 300 dpi), not tried on a real board, and the margin is thin: see Platform support in the README.
- The disc reader was tried on one real USB drive with one damaged Video CD. A healthy data disc, a scratched photo disc and a DVD were not tried on a real drive yet. The files and videos of a Video CD are not read yet.

## [v1.27.0] - 2026-12-23

### Added

- **Disc page:** read old backup CDs and DVDs, damaged ones included, into an image on the server, then list and download their files (single files, a ZIP, or the image). Unreadable areas are skipped first and retried in smaller steps, a stopped or interrupted read continues where it was, and bad parts can be retried later in another drive. Files show as whole or partly recovered; a notice says when files may be missing from the list. Reads ISO9660 (Joliet, Rock Ridge, several sessions) and UDF 1.02 to 2.50.
- **`immascan-ripper`:** the small program that reads the drive (Rust, no open port). As the new image `immascan-ripper` for a drive on the server (compose profile `ripper`, off by default), or as a `.deb` or `.tar.gz` for another Linux computer (amd64, arm64), paired with a one-time code under Settings > Disc readers. Set-up: `deploy/README.md`.

### Changed

- Buttons, confirmations, progress bars and error messages look and behave the same on every page.

### Known limits

- Tested on emulated drives, and since the release on one real drive with one damaged Video CD.
- A healthy CD can show 4 KB of damage at its very end: the two empty sectors some writers leave there. No file is affected.
- Photos and videos from discs cannot be imported yet, Video CD tracks are not read, and the program runs on Linux only.

## [v1.26.1] - 2026-12-22

### Fixed

- Orientation benchmark at first start: a model whose first two photos average over 2 s a photo is stopped there (its time is that mean, its accuracy counted on those photos, and Settings shows "of 2"), and v1 is timed in one pass (its time never decides the pick). On Pi 4 / 3B+ class CPUs the benchmark now holds the worker about 15-72 s instead of 45-215 s (estimates from the 2026-12-19 Pi simulation).
- Scanner discovery (mDNS): a reply whose instance name holds invalid UTF-8 that grows past the 63-byte label limit when read is skipped, so it no longer breaks the follow-up question for the other scanners in the same packet.

## [v1.26.0] - 2026-12-18

### Added

- Settings > Debug also logs each printed-date read (OCR) while the switch is on: the lines read with their confidence and border side, the date hint and its precision, the time, and the outcome: hint applied, a different date set (corrected), dismissed, left alone when the photo was marked ready or exported (ignored), no text, failed, or the photo deleted before a decision. The final date you set is recorded so hints can be scored. Separate **Download (CSV)** / **Download (JSON)** for this log; **Clear log** empties both logs. The log keeps the text read from print borders, which may include names. In the CSV, cells that start with `=`, `+`, `-`, `@`, a tab or a carriage return get a leading apostrophe so spreadsheets do not run them.
- `scripts/pi_bench.py`: a synthetic Pi-class benchmark (time and peak memory for split, orientation v1/v2, render and printed-date OCR) run inside the core image under a CPU/memory cap. Results in `reports/20261218_0450_m33-pi-bench/`.

### Fixed

- Review compare: pinning A and then changing the current look (for example keep print tone) no longer changes A's label; the `+N` count shows on the Now side only. The A/Now labels keep their size when `+N` appears and use the accent colour, on the photo (phones) and under it (desktop).
- Review: comparing a photo with its duplicate of a different shape shows both side by side at their own ratios instead of stretching one over the other (the slider, alternate, hold and loupe are off in that view).
- Scanner discovery lists scanners that answer with the PTR record alone (a follow-up SRV/TXT query asks for exactly the received name, including dots and non-ASCII characters in it) and sends the query on every up IPv4 interface of a multi-homed host.

## [v1.25.0] - 2026-12-18

### Added

- Settings > General: **Debug**, with **Log orientation guesses** (off by default). While on, each newly cut photo writes one line of numbers: both orientation models' scores for each quarter turn (both run, so cuts take longer), the turn chosen, unsure and its threshold, the model in use with its checksum and what chose it, faces found per turn, each model's time, the photo and page size, dpi and source. When you turn the photo, mark it ready or export it, the line records whether the guess was kept or changed (and to what). No pictures or names are recorded. A failing model is noted in the line and never stops a cut; the model not in use runs after the cut is saved. The block shows the counts (kept, changed, not decided, deleted before a decision) and has **Download (CSV)**, **Download (JSON)** and **Clear log**.

### Changed

- Review on a phone: the settings under the photo get the larger share. The pinned photo with its compare bar takes about 40 % of the height (38 % on short screens, was 55 %), the side labels and their `+N` chips sit on the photo's bottom edge (the `+N` list still opens below them), and the `‹ Ready ✓ ›` bar is slimmer. The warnings on the photo (orientation unsure, duplicate) are short pills in its top-left corner ("⚠ Orientation", "⚠ Duplicate"); a tap opens the whole text and **Compare**, Escape or a tap elsewhere (another pill too) closes it; a screen reader reads the whole warning on the pill. Desktop keeps the long form. The room for the settings between the tool row and the Ready bar went from 32 to 48 % of the screen at 430x932, 29 to 45 % at 430x740 (a Pro Max with the browser's bars), 31 to 47 % at 390x844 and 27 to 45 % at 375x667.

### Fixed

- Orientation benchmark: a damaged stored result no longer breaks Settings or cuts (v1 is used); a failed benchmark is queued again only by a new app version instead of at every start, and Settings says it failed; the time per photo is the median of three passes when the first lands near the 1 s limit (700 to 1400 ms), else that one pass, so a clearly fast or slow host holds the worker at first start for one pass only; with a worker container, Settings shows the worker's `IMMASCAN_ORIENTATION` (it cuts), not the API's.
- Review: a look pinned as A holds its own tone choice. An unset "Keep the print's tone" is written into the pin (the preset's own), so A is never worked out again with a tone default changed later, and a pin taken while its look was still saving takes the tone the server wrote in. (The reported case, A following the tone checkbox on a phone, did not reproduce in Chrome.)


## [v1.24.1] - 2026-12-18

### Fixed

- Release workflow: the job that moves `:latest` to a release promoted to main now waits (up to 15 min) for that release's images instead of failing when main is pushed right after the tag; `:latest` had stayed on an old release since v1.20.0.

## [v1.24.0] - 2026-12-17

### Added

- Settings > General: **Orientation model**. Both orientation models now come in the image. At the first start a short benchmark times them on 10 public-domain photos that ship with the app and uses v2 (more often right, fewer "orientation unsure") when it takes under a second per photo on your machine, else v1 (fast). The block shows the model in use, each model's time per photo and how many of the 10 it got right, a **Run benchmark again** button with progress, and a choice of Automatic, v1 or v2 that sticks over later benchmarks. Photos already cut keep their rotation.

### Changed

- `IMMASCAN_ORIENTATION` is unset by default; when set (`v1` or `v2`) it still forces the model, over the Settings choice.
- The image build fails when an orientation model cannot be fetched or does not match its checksum (it used to skip them while unpublished).

## [v1.23.0] - 2026-12-17

### Added

- Review > Details: a date a photo lab printed on the white border ("JUN 74", "12.08.1983") is read after the cut and offered as "Printed on the print: JUN 74 → June 1974" with **Use this date** (with Undo) or **Dismiss printed text**; other printed words search places. Never written without you; month and full dates only. A small text-recognition model (PP-OCRv3, Apache-2.0) ships in the image and runs as a background job after the other waiting work, about half a second per photo on a PC.

## [v1.22.0] - 2026-12-17

### Added

- Jobs: filter the list by status and kind, and load older jobs with **Load more**.
- Settings > General: **Colour theme**, same as this device (default), light or dark, kept in this browser and applied before the page shows.
- A reverse-proxy example with HTTPS (Caddy): `deploy/compose.proxy.example.yaml` and `deploy/Caddyfile`, see README "Reverse proxy with TLS".

### Changed

- Settings: each setting's help is behind an (i) next to it (hover, tap or keyboard focus; Escape closes it) instead of a line of text under it.
- Review and Gallery show every photo; they stopped at the first 200. A batch action on more than 500 selected photos says "Select at most 500 photos at once".
- Long jobs report how far they are: exports (per photo), cleanup, tiling old masters and re-embedding faces; the Jobs screen shows the percentage and the progress bars fill.
- A failed export job shows "Some photos were not exported" on the Jobs screen (the job error is the code `export_failed`).

### Fixed

- Header: the running-jobs link keeps its name for screen readers (its live status moved inside it).

## [v1.21.0] - 2026-12-17

### Changed

- Restore: **Strong colour cast** now balances the red, green and blue midtones over the whole picture, so it undoes a dye that faded more than the others (the orange or red cast of an old colour print), which Faded colour leaves: on synthetic dye-faded prints ΔE 4.6–5.2 against Faded colour's 7.3–10.9. It also takes a scene's own overall tint, so on a cast that Faded colour already removes it is a little further from the original (ΔE 1.3–2.3 against 0.6–1.4).
- Restore: **Dark or underexposed** lifts the midtones less (to a median lightness of 0.40, was 0.45): on a print that is only underexposed it now matches Faded colour instead of overshooting, and on a print printed too dark (midtones sunk, whites kept) it brings back what Faded colour cannot (ΔE 3.1–3.4 against 11.2–20.7).
- Review: a preset that looks the same as an earlier one on the photo says so under its name ("Same as Faded colour on this photo").
- Restore: a kept tone (Sepia, or "Keep the print's tone") no longer clips a colour channel at the darkest and lightest tones; the tone thins there just enough to stay in range, and the in-browser preview now matches the render there too (it missed by up to 34 levels on a few pixels).
- Automatic restoration: a yellowed colour print with little colour of its own is no longer taken for a sepia print (its colours leave the tone's hue line, a toned print's do not); it gets Strong colour cast.
- Review: the local-contrast preview no longer decodes the whole master for every change (about 1.2 s → 0.4 s for a 12-megapixel photo on x86), and the colour fit of a look is kept, so switching back to a look, the colour table, the preview and Advanced reuse it.
- Photos cut before v0.8.0 have their master rewritten once as a tiled TIFF (same pixels) by a background job after the first start, so rendering them rotated needs about a third of the memory; their processed version moves along, so nothing is processed again for it.
- Photos not yet exported that use Strong colour cast, Dark or a kept tone are processed again once, in the background after start, so they show the new look; their settings are unchanged. Faded colour, Black and white and neutral looks are left as they are.

## [v1.20.0] - 2026-12-17

### Added

- Orientation model v2 (m15), opt-in with `IMMASCAN_ORIENTATION=v2`: a small head of our own on the DINOv2 ViT-S/14 model the app already ships for near-duplicates, which scores how upright each of a photo's four quarter turns looks. On the test split (2,721 photos, 512 of which chose the head design) it is right on 93.2 % (clean) and 92.3 % (old-print look), against v1's 90.2 % and 88.4 % (94.0 % / 93.0 % on the 512 untouched test photos), and flags fewer photos "orientation unsure" (20-23 % instead of 32-40 %); confident mistakes are 0.40 % clean and 0.55 % with the old-print look, against v1's 0.48 % and 0.37 %. It stays off by default: it misses its 95 % target on clean photos and takes about half a second per photo on the CPU, where v1 takes about 20 ms. A larger DINOv2 ViT-B/14 reached about 96 % on both (512 untouched test photos, 1,024 training photos), at 3.3 times the cost of ViT-S; it is not shipped (`reports/20261217_0541_orientation-v2/`). The head (26 KB, `orientation-v2.npz`, sha256-pinned) comes from the `orientation-v2` release asset, fetched at image build and by `scripts/dev_models.sh` and skipped while unpublished; v1 is used when it is absent or does not match its pin.
## [v1.19.1] - 2026-12-17

### Fixed

- Review, Compare: when the server settled the tone choice (keep tone) of a preset more than 0.4 s after the switch, "Before last change" and the `+N` chip counted that answer as a second edit; it now replaces the first.
- Settings > Scanners: Remove on a way stayed disabled for the 10 s or more the detected-devices list takes to refresh; it only waits for the scanner list now.
- Jobs: a queued job cancelled by deleting its photo shows as Cancelled, not Failed.

### Changed

- Development: the gate runs pytest on 6 xdist workers (`-n 6 --dist loadfile`); single-test runs stay serial.

## [v1.19.0] - 2026-12-17

### Changed

- Review on a phone: the photo and its compare bar stay pinned at the top (about 55 % of the screen) while only the panel scrolls under it, also with Advanced open; the compare bar's buttons scroll sideways in one row instead of wrapping. Landscape phones (height up to 520 px) keep the photo unpinned, as before, and it unpins while you type in a text field of the panel so the phone keyboard never hides the field.
- Review: the tabs are an icon tool row (Colour, Dust, Details, Faces, Crop / Rotate), and the preset list is a strip of buttons: tap one to apply it, press and hold (0.3 s) to preview it on the photo, release to go back. Holding never saves and never counts as "Before last change". Desktop uses the same parts side by side.

### Fixed

- Review, Compare: turning on local contrast shows the look's colour on the right while the server preview loads, not the older saved render.
- Review: rotating while the photo list refreshes could leave the preview turned the wrong way; the photo list no longer refreshes on a timer while the rotation saves.
- Review, Compare: a `+N` popover opened by hovering closes on Escape without swallowing it, so Escape still clears a multi-select.

## [v1.18.0] - 2026-12-17

### Added

- Settings > Scanners, Network scanners: "Found on your network" lists the eSCL (AirScan) scanners that answer mDNS and are not added yet (`GET /api/scanners/discovered`); "Add" opens the add-by-address dialog with the address filled in, so the local-network check and the certificate question are the same as for a typed address. It needs the host network on Linux (the list is empty otherwise) and a scanner that sends its address and port with its answer. No new dependency: a small standard-library mDNS query. Checked against a real eSCL scanner on amd64; the support matrix says "pending" for arm64.
- Offline maps show names (places, roads, water, points of interest), house numbers and route numbers in the app's language, drawn with the browser's own fonts (nothing extra is downloaded, every script shows). Town dots, the shield shapes behind route numbers and one-way arrows are left out.

### Changed

- Duplicates: the pHash/dHash check also matches a rescan that is turned a quarter, half or three quarters (the new photo is hashed at its four turns against the stored upright hashes, like the image vectors). The limits and the stored hashes are unchanged.
- The nearest place for a map click prefers GeoNames populated places (feature class P), so a village without a population figure is no longer passed over for a populated area or town farther away (migration 0013). Place packs installed before keep the old rule (a population above zero) until they are downloaded again.
- The model runner image is smaller: 378 MB instead of 476 MB unpacked (amd64); test suites, unused ONNX Runtime and numpy tools, the ONNX Runtime C library and Pillow's AVIF, WebP, font and colour-profile parts are no longer in it.

### Fixed

- Faces: two re-keys of the model runner at the same moment (a face job and the Models page noticing a pack change together) no longer fail with a database error or `runner_pack_taken`; the second one follows the first.
- Settings > Scanners: when every way of a scanner fails and it has two SANE ways, the "Scanner moved" repair is offered for the way whose device is gone, not for the first SANE way. The 409 `scanner_device_missing` problem from `GET /api/scanners/{id}/options` now carries `missing_path`.

## [v1.17.0] - 2026-12-17

### Added

- Export targets can be edited (Export page, **Edit**): name and settings; a stored password or key stays unless a new one is typed. Pointing a target at another server, user or share still needs the password (or key) again.
- SFTP key login: a target can hold an RSA, ECDSA or Ed25519 private key (OpenSSH, PEM or PKCS#8 form; DSA and security-key types are refused with `key_invalid`), stored encrypted and never returned (`private_key` on `POST`/`PATCH /api/targets`, `has_key` in the list; migration 0012). With a key, the password field is the key's passphrase. A key that cannot be read is refused when saved (422 `key_invalid`, `key_passphrase_required`, `key_not_encrypted`). Changing the endpoint of a key target needs the key itself again, not just its passphrase.
- Targets declared in the compose file: `IMMASCAN_TARGET_<ID>` (JSON kind, name, config) with `IMMASCAN_TARGET_<ID>_SECRET_FILE` and `_KEY_FILE` (Docker secrets). Read at start and stored encrypted like typed secrets; they cannot be changed or deleted through the API (409 `target_provisioned`), so the secret only goes to the server the file names. A wrong declaration, or one that fails in any other way, is skipped and logged by ID and code (or error type) and never stops the start. A `host_key` in the declaration re-pins a server whose key changed. `provisioned` in the target list.
- Lossless export: the Export options offer TIFF (`format: "tiff"`), made from the master with the photo's edits applied (8-bit sRGB, never from the JPEG render) and tagged like the JPEG.
- The master sent with an export now carries metadata: date, place, description, keywords, names and its rotation as EXIF orientation (no face regions: the master is not turned). The stored master is untouched.
- A hint when the export folder is not mounted: Folder targets fail with `export_root_missing` instead of "not writable", and the Export page says so (`GET /api/targets/folder-root`).

## [v1.16.0] - 2026-12-17

### Added

- Review, Compare: compare any two colour looks, not only against the original. Choose the left side on the compare bar — **Original**, **Pinned A** or **Before last change** — against **Now** on the right. **Pin as A** (updates to **Update A** once pinned) stores the whole current look (preset, tone, local contrast, strength and Advanced overrides) per photo in the browser and clears it on a photo switch, crop or rotation change; **Before last change** compares with the look that rested on screen (400 ms) before your latest edit.
- Review, Compare: **Alternate** toggle crossfades between the two sides every 2.5 s (0.4 s fade) on the full photo with a side label showing which is up. Off by default; a tap on the photo, the toggle or hiding the tab stops it, and `prefers-reduced-motion` switches with a hard cut.
- Review, Compare: one-line labels per side show the preset name plus a `+N` chip for the other settings that differ between the two sides; tapping or hovering the chip opens a popover listing only the differing settings as `A → Now` rows (settings with no effect, such as local-contrast clip limit with local contrast off or neutral balance with tone kept, are not counted).
- Review, Compare: looks with local contrast (CLAHE) preview without waiting for a render job via `POST /api/photos/{id}/colour/preview` (preview-size JPEG, cached per look in the browser, short spinner on the loading side); colour-only looks stay instant in the browser through the colour table.

### Changed

- Review, Compare: **Show what changed** (`D`) now compares whichever two sides are shown (Original, Pinned A or Before last change against Now) and sees local contrast as well, using the server preview when either side has local contrast on.
- API: `PhotoOut` now carries `rect` (the photo's crop rectangle) so clients can detect crop changes and clear a pinned look.

## [v1.15.1] - 2026-12-17

### Fixed

- Photo delete now cancels a photo's queued render, dust or face jobs instead of refusing with 409 `photo_processing` while they wait (running jobs and scan re-cuts still refuse the delete).
- Cleanup now removes a scan and its raw file even when an exported photo's master file is gone, once every photo cut from the scan is exported or deleted; uncut photos without a master still keep their raw scan.
- Tests: the 16-bit split test waits for the render job and verifies the rendered image over HTTP instead of calling `imaging.render` directly.
- Tests: `test_export_carries_the_rotation` rotates through the API and waits for the photo's render jobs instead of racing the background dispatcher.

## [v1.15.0] - 2026-12-16

### Added

- Keep print tone default: Settings > General (next to automatic colour correction) and each album's presets choose whether newly cut photos keep the colour of a toned print: "Per preset" (today's behaviour: the preset and the automatic pick decide), "Always" (any preset keeps the tone) or "Never" (the tone is always neutralised, also against the automatic pick and Sepia). The photo's own "Keep the print's tone" switch in Review still wins. It resolves photo > album > global and is stored on the photo when it is cut, so a later change reaches only photos cut afterwards (`keep_tone` on `GET`/`PUT /api/settings/auto_colour` and in album presets). Switching the preset in Review falls back to the default; a `PUT` from an older client without `keep_tone` keeps the stored value.
- Review, Compare: a "Show what changed" toggle (key `D`) circles the one or two regions that changed most between the look before your last change and the current one (the original while nothing was changed yet). It is worked out in the browser from a small copy of the photo, ignores shifts below what the eye sees, and says "No visible difference" when nothing is left. A change in local contrast alone is not detected.
- People: a birth date can be a year, a month and a year, or a full date (`birth_month`, `birth_day` next to `birth_year`, migration 0011). A date that cannot exist is refused with 422 `invalid_birth_date`; `PATCH` checks the merged result and refuses it instead of clearing a month or day for you. A life stage counts whether the birthday had passed only when both the birth date and the photo's date have a month (and a day, for the day); otherwise it counts by year as before. A change to any part of the birth date recomputes the stages of the person's samples whose photo still exists, and a stage you set by hand stays.

### Fixed

- Turning dust removal off, or changing its method, no longer fails (409 `dustmask_not_found`) on a photo whose automatic mask is not ready yet; only a new approval needs a mask.

### Changed

- The Settings and People texts that said "birth year" now say "birth date".

## [v1.14.0] - 2026-12-16

### Added

- Settings > General: "Remove dust automatically" (off by default), next to automatic colour correction (`GET`/`PUT /api/settings/auto_dust`). When on, every newly cut photo starts with dust removal on and its mask approved; the detection job runs right after the cut and the photo is re-rendered with the mask applied. The mask can still be edited, or removal turned off, per photo in Review.

## [v1.13.0] - 2026-12-16

### Added

- Photo delete: a Delete button with a confirm step in Review (the open photo or the ticked ones) and in the Gallery (per photo and in the large view), backed by `DELETE /api/photos/{id}` and `POST /api/photos/delete` (all or nothing). It refuses a photo that is still processing (409 `photo_processing`) or has an export waiting or failed (409 `photo_export_open`). Files and rows go as in cleanup: faces you named stay in People with their crops, unnamed ones go, and the raw scan goes with its last photo.

### Changed

- Ready photos can move to another album, in the Gallery and in Review's Ready list; only exported photos (409 `photo_exported`) and photos with an open export (409 `photo_export_open`) are refused now. `photo_finished` is gone.
- Review: the loupe follows the pointer instantly. It loads the full-resolution render once (`GET /api/photos/{id}/image?variant=render`, now the stored JPEG as it is, cached for a year per version, 409 `render_pending` until the render exists instead of running the pipeline in the request) and shows it at 100 % in the lens. The `/api/photos/{id}/loupe` crop endpoint is removed.
- Dust editor: zoom (wheel, pinch, buttons, `+` `-` `0`) and pan (middle mouse button, or the Move button); the brush keeps its size on screen. A finger paints only after a moment or a few px of movement, so a pinch leaves no dot.

### Fixed

- A change to a person's birth year recomputes the life stage of their face samples whose photo still exists (it was only set when a face was named); a stage you set by hand stays, and saving a person without a new year changes nothing. Samples whose photo is deleted keep their stage.
- Deleting a photo clears the duplicate flag of the photos that pointed at it, keeps the raw scan when a deleted photo was never cut (no master file), and is refused while a render, dust or face job for it, or a split or crop of its scan, is waiting or running. A face job whose photo is gone ends quietly.
- Tests: the scanner manual-merge test no longer races the job dispatcher.
- Review: the album move also shows in the Ready list; the delete confirm is titled and starts on Cancel; after a delete the next photo opens only if you are still on the deleted one.

## [v1.12.1] - 2026-12-15

### Fixed

- Scan: when the scanner refuses to start (Epson Scan 2 says "Document feeder out of documents", also on the flatbed while a paper or ink warning waits on the panel), the job fails with `scanner_not_ready` and the Scan page says to check the scanner's panel, instead of the generic scan error. It does not move on to another way of the scanner.
- Places packs: a pack import swaps its rows by a staging pack id instead of FTS5 row ids, so a failed import can never remove another pack's rows.
- Review editor (m16 whole-branch review): the autosave queue refreshes its starting values when the photo's data reloads; a failed write settles instead of staying pending, and a face box whose face is gone drops its draft; Enter in the place search acts on the text as typed now, not on a stale result list; the page's arrow keys leave the map and text fields alone; the nearest-place map click prefers a populated place within 25 km; Undo of a batch place or date restores the album's inherited value where the photo had it.

## [v1.12.0] - 2026-12-15

### Added

- Scanner records (m21): one scanner is one record with its ways in (USB Epson Scan 2, USB SANE, Wi-Fi eSCL), kept in a new `scanner_paths` table. Settings > Scanners shows one card per scanner with its ways in order, the first marked preferred, and a Remove button per way (the last way removes the scanner). A detected device or eSCL address whose serial number matches a scanner becomes a way of that scanner; "These are the same scanner" (`POST /api/scanners/{id}/merge`) merges two scanners by hand and keeps the name and defaults of the one you pick.
- Scan fallback (m21): a scan takes the preferred way and moves to the next only when the device cannot be reached or is not found; the job records the way used and why it moved on, and the Scan page shows that note. A resolution the way does not offer snaps to the nearest one.

### Changed

- Migration 0010 moves every scanner's device into one way and merges legacy scanners whose serial numbers match. Ways added before this version usually have no stored serial, so merge them once with "These are the same scanner"; new ways merge automatically by serial. Serial numbers are not stored in git or logs and are not shown on scanner cards; the detected-devices list shows device names, which can contain one. `GET /api/scanners` no longer returns device names or URLs.
- Settings > Scanners offers the repair for a replugged USB way ("Find it again" or pick the device) even when an eSCL way of the same scanner still answers: `GET /api/scanners/{id}/options` carries `missing_path`, and the repair is `POST /api/scanners/{id}/paths/{pid}/rebind`. `POST /api/scanners/{id}/rebind` and `PATCH` with `sane_device` are gone.

## [v1.11.0] - 2026-12-15

### Added

- Map region and place pack downloads (m17): downloads under Settings > Places & maps show live progress (a bar and percent, plus MB for a region whose size was estimated on the page) and can be cancelled while queued or running (`POST /api/jobs/{id}/cancel`, `GET /api/jobs?kind=`); a cancelled download leaves no partial file or rows, a download that already finished stays installed, and a cancelled job cannot be retried (start a new download instead). After a crash, partial download files are removed at the next start.

### Changed

- Settings (m17): four tabs (**General**, **Scanners**, **Drivers & platform**, **Places & maps**); Platform support merges into **Drivers & platform** and Maps merges into **Places & maps** (the old `/settings/platform` and `/settings/maps` URLs redirect to the merged pages).
- Settings forms (m17): help texts sit directly under their field labels and are linked to their controls with `aria-describedby`.

## [v1.10.0] - 2026-12-14

### Added

- Review editor (m16): on a computer the photo fills the left of the window and a panel on the right holds tabs (Colour, Dust, Details, Faces, Crop / Rotate) with only the open tab's controls and Ready pinned at its foot; a filmstrip under the photo moves between photos. On a phone (below 900 px) the photo stays at the top while you work, the tabs stick under it, and a bar at the bottom holds ‹ Ready ›. Review keeps the full window width with the other screens' side padding.
- Multi-select on the filmstrip (m16): Shift/Ctrl-click on a computer or "Select" on a phone; the photo area shows the chosen photos and the Details tab and Ready apply to all of them. It replaces the separate batch list.
- Place picking (m16): one panel with the search field, the results and the map; results show on the map too, arrow keys move through them and pan the map. A click on the map names the point after the nearest place in an installed places pack (`GET /api/places/nearest`, within 25 km); with no pack covering it and online search on, it asks Nominatim and offers that country's pack for download; otherwise the point keeps its coordinates as its name.
- Details save themselves (m16): a picked place saves at once with "Saved · Undo"; date and description save when you leave the field. Undo in a batch gives every photo its own previous value. An invalid date stays in its field with its error and keeps you on the photo; a field emptied in a batch is never written.
- Faces (m16): Undo for a moved or resized face box (button and Ctrl+Z in the Faces tab).

### Changed

- Loupe (m16): a lens that follows the mouse or finger over the photo (raised above the fingertip on touch) instead of a separate view.
- Before/after (m16): the divider moves only by dragging its handle, from where it is; a touch elsewhere on the photo leaves it alone.
- Rendering (m16): the "Rendered photo is updating…" line is gone; a small spinner shows in a corner of the photo only when a render takes longer than 300 ms, and nothing moves.
- Places packs (m16): a coordinate table (migration 0009, filled from installed packs on upgrade) makes the nearest-place lookup fast on a Raspberry Pi.

## [v1.9.0] - 2026-12-14

### Added

- Restoration (m20): a test set of 51 openly licensed scans of real old prints (faded colour, strong colour cast, black and white, sepia, dark, plus a few colour prints in good condition), listed with source and licence in `reports/20261214_0357_restore-presets/manifest.csv` with their baseline numbers; the images stay outside the repo. `tools/restore_probe/measure.py` measures cast, clipping, contrast and tone before and after restoration and draws contact sheets.
- Restoration presets (m20): Faded colour (the previous algorithm, renders unchanged), Strong colour cast, Black and white (neutral grey), Sepia (restores contrast, keeps the tone) and Dark or underexposed (also lifts the midtones; picked by hand only). The newer presets use gentler end points, so less clips. "Keep the print's tone" works with every preset: it fixes only the levels; unticked on Sepia it gives sepia to neutral. Review has a preset picker and the toggle; the instant preview and the render cache follow both.
- Automatic restoration (m20): with it on, each new photo gets the preset its measurements call for (lightness, whites, colourfulness, overall tone and its hue, hue spread, colour variety), applied at once, or none when it looks fine. Review says which preset and why, with the photo's numbers, and the Compare slider checks it against the original. The README explains the rules and thresholds ("How automatic restoration chooses a preset"); they rest on a small real set. On it, all five colour prints in good condition stay untouched.
- Restoration presets (m20): the Advanced controls show the starting values of the chosen preset and tone setting (`GET /api/photos/{id}/colour/auto?preset=&keep_tone=`), and gain a midtone-lift step that works with every preset (`advanced.lift`, 0.5–1). The instant preview matches the render closely for every preset: the colour table has 65 entries per channel for a midtone lift (`X-Lut-Size`). A kept tone keeps its full strength up to black and white (the user's choice), so on strongly toned prints a few pixels at the ends clip and the preview can miss them by more.
- Default restoration preset (m20): in Settings next to "Restore photos automatically" (`PUT /api/settings/auto_colour` takes `preset`: `auto` or a preset) and per album (`presets.colour_preset`; `null` follows the setting). A fixed preset is applied to new photos instead of the automatic pick while automatic restoration is on; while it is off, nothing is applied and the photo's preset picker starts there.
- Restoration tests (m20): synthetic aged prints for each type (faded, yellowed, magenta, black and white, sepia with and without its tone, dark), made from the test scene and a public-domain photo. Each is restored with its preset and must land within a set colour error of the clean picture; the sepia tone must keep its hue, and the automatic pick must name the preset. `tools/restore_probe/synthetic.py` writes the before/after numbers to the report folder, next to Faded colour's result on the same print and what automatic restoration applies. On these prints Strong colour cast is no better than Faded colour and Dark is worse; the tests pin only what each preset does that Faded colour cannot.

### Changed

- Automatic colour correction is now "Restore photos automatically". It no longer switches on only for faded prints: black-and-white, sepia and strongly cast prints get their own preset too, and dark prints get Faded colour (the Dark preset and its midtone lift are never chosen automatically). When it is off, nothing is suggested or applied, as before.
- API (m20): colour settings carry `preset` (`faded`, `cast`, `bw`, `sepia`, `dark`; default `faded`) and `keep_tone` (`null` = the preset's own). A photo's `colour` also carries `pick` (`preset`, `reason` code, `keep_tone` and the measurements), which only the server writes; a `pick` sent in a PATCH or a colour-table request is ignored. Render versions cached before this release keep their keys: switching a setting back still finds them.

## [v1.8.1] - 2026-12-14

### Security

- Faces: a runner address that names the compose runner in another spelling (another letter case, as stored before v1.8.0, a trailing dot, a Unicode full stop or fullwidth letters, or another port) skipped the key proof, so face crops could reach whatever host the LAN's DNS answered for that name while the runner was down. Every spelling of that name now proves the key first, and its licence, pack and weight requests are signed like the default address's.

## [v1.8.0] - 2026-12-14

### Added

- Face recognition (m19): the InsightFace model runner ships in the compose files and runs by default, idle and without weights until you accept the licence; `IMMASCAN_FACE_RUNNER=0` in `.env` turns it off. It publishes no host port and keeps the other services' hardening (read-only root, all capabilities dropped, no new privileges, uid 10001); its weights, acceptance record and key live in the `insightface` named volume, which the app mounts read-only.
- Settings > Models (m19): the runner is filled in by itself once it answers and proves it holds the key in its volume (a nonce answered with HMAC-SHA256; the key never crosses the network), so another host answering on that name is never added (`runner_unverified`, `runner_key_missing`). The page shows InsightFace's licence text word for word with a link to its source (pinned to a commit) and an **Accept and download** button; the runner records the acceptance in its volume before it downloads anything, and refuses an acceptance that is not signed by the app or names another text (`runner_unauthorized`, `licence_changed`). `IMMASCAN_ACCEPT_LICENCE=true` writes the same record.
- Faces (m19): before a job or request sends face crops to the compose runner, the runner at the address its name resolves to proves its key again, and the crops go to that same address; a failed proof sends nothing (`runner_unverified`, also shown on the Models page for a registered runner). The app shows a licence text only when its hash matches. Runner addresses are stored with a lowercase host.
- Faces (m19): when the app has no key for the runner at the default address (the old README's `model-insightface` block in `compose.override.yaml` mounts another folder), nothing is silent: Settings > Models shows `runner_key_missing` with a link to the README upgrade note, and a face detection job saves its boxes, sends no crop and fails with that code (re-embedding too).
- Face recognition (m19): two InsightFace packs, buffalo_l (ArcFace R50, 174 MB) and buffalo_s (MobileFaceNet, 14 MB, pinned like buffalo_l); with no choice the runner serves buffalo_s on arm64 and buffalo_l elsewhere. Settings > Models switches the pack (same licence, no second acceptance); the runner keeps one pack's weights, and if it was in use every crop is re-embedded once the new pack is ready (old vectors stay). A runner whose pack changed by itself (e.g. `IMMASCAN_MODEL` dropped) is followed without opening Settings: at the app's start and at the start of every face batch the app reads the served pack from the proved address, switches the row and the active embedder, sends no crop under the old pack's id (`runner_pack_changed`) and queues one re-embed as soon as the pack is ready.
- Settings > Models (m19): status per runner (not downloaded, downloading with a progress bar, ready, error with its reason and Download again) (only when this licence text is on record; otherwise the licence is shown again with Accept and download, so nothing is accepted unseen) and Remove weights, which deletes the weights and the recorded acceptance (refused while in use; `runner_busy` while a download runs). A stale partial download is removed before a new one.

### Changed

- Compose: `IMMASCAN_MODEL` is no longer set (per-CPU default; it still pins a pack when set). Runner API: signed `POST /select` and `POST /remove`; `/info` adds `progress`, `packs` and `accepted`, `id` is the served pack, and `/embed` names the pack that made the vector. Typing the compose runner's address in Settings goes through the same proof as filling it in. Core API: `PUT /api/models/{id}/pack`, `DELETE /api/models/{id}/weights`; models add `error`, `progress`, `packs`, `compose`.
- Model runner API: `/info` adds `licence_text`, `licence_sha256` and a commit permalink as `licence_url`; new `GET /prove` and `POST /accept`. Core API: `POST /api/models/{id}/accept`; `GET /api/models` adds the licence fields per model and `default_runner`. New settings `IMMASCAN_MODEL_RUNNER` (default `http://model-insightface:8471`, empty: no automatic runner) and `IMMASCAN_MODEL_RUNNER_TOKEN`. Dev compose: the runner uses the `insightface` named volume as uid 10001 instead of `models/insightface` under the dev dir (weights are downloaded once more). A `model-insightface` block in `compose.override.yaml` from the old README must be removed (README, "Upgrading from the old runner block").

## [v1.7.0] - 2026-12-14

### Added

- Scanner drivers (m18): the allowlist knows Epson Scan 2 6.7.80.0 too (it lacks some newer models, such as the L3350), and on amd64 also accepts the core and plugin `.deb` from inside the bundle, uploaded on their own. Each entry carries brand and product; the USB ids of the scanners a release supports are stored once per release. With files of several versions uploaded, preparation uses the newest one; a plugin `.deb` pairs with the core of its own release.
- Scanner drivers (m18): a refused upload now says why and what to get instead: a folder (the browser names it before uploading; on Windows, drag the downloaded file, not the folder Explorer opens), part of an unpacked download, an incomplete or damaged download of a known file, Epson Scan 2 of a version ImmaScan does not know yet, an Epson package it does not use (such as the `.rpm` bundle), or an official file for the other platform. The download section names the newest version ImmaScan knows per platform and links Epson's download center. `GET /api/drivers` returns this machine's `arch`.
- Scanner drivers (m18): the page shows your Epson scanners and which file each needs: devices on USB are found by their USB id through sysfs (no driver needed yet), scanners added in Settings by model name through a small hand-kept model table in the allowlist (the L3350 to start); an unknown model says ImmaScan cannot tell and points to Epson's site instead of guessing. It lists the versions ImmaScan knows with how many USB devices each supports, warns when an uploaded or prepared version does not support a connected scanner (the file is still kept), and names uploaded files that are not used because they belong to another release. The allowlist is now an object: `models`, `releases` (the supported USB ids once per release) and `files`; `GET /api/drivers` adds `releases` and `scanners`, and the status adds `unused`.
- Scanner drivers (m18): no `docker compose up -d` after an upload any more. The `drivers` service is now a watcher (`restart: unless-stopped`, same isolation: no network, uploads read-only, writes only the `drivers` volume and `/tmp`, read-only root file system, uid 10001, all capabilities dropped, no new privileges): it notices new files, the licence choice or a retry within seconds and prepares right away; the page follows it ("Preparing the driver…") and the app uses the driver at the next scan. A recreated container keeps the prepared driver (inputs are compared by their sha256 names). Each file is opened without following links, must be a regular file of its allowlisted size, and is copied (bounded) into the volume's private stage and hashed there; only that copy is unpacked. Each preparation fills a new generation that one relative `current` link swaps in, so a failed or interrupted run (`docker stop`) keeps the working driver and a scan in progress keeps its files; the next start runs it again, the page says which version stays in use, and a replaced generation stays through one more preparation before it is removed. After errors the watcher backs off up to 5 minutes. The manifest is replaced atomically. The page shows `docker compose up -d` only when a change sits unhandled for 30 s and no preparation is writing its log (silent for 5 minutes counts as cut off). The compose files (and the one inside the image, which the updater syncs) change accordingly.
- Scanner drivers (m18): the page lists scanner brands, each with its driver, its own official driver site and a status: Epson Scan 2 supported, HP (HPLIP), Canon (ScanGear MP) and Brother (brscan) planned. The allowlist carries `brands`; the Epson link comes from its brand entry instead of every file (`page` removed from the file entries); `GET /api/drivers` adds `brands`.
- `scripts/driver_allowlist_add.py <file>`: prints the allowlist lines for a genuine Epson Scan 2 bundle (the bundle plus its core and plugin `.deb`) or source tarball: sha256, size, version, and the release's supported USB ids read from the package's own model files, so a new Epson release is a small reviewed change; it refuses a file already on the allowlist.

### Changed

- API, scanner drivers (m18): a refused upload is `result: "rejected"` with a `reason` code (`driver_unknown_file`, `driver_damaged`, `driver_unpacked`, `driver_unknown_version`, `driver_wrong_package`, `driver_wrong_arch`) instead of `result: "unknown"`; the driver status's `restart_needed` is replaced by `pending` and `stalled` (plus `kept` after a failure); allowlist file entries no longer carry `page`.

## [v1.6.2] - 2026-12-14

### Fixed

- Layout: Gallery uses the same page column and side margins as the other screens; Review keeps the full width until its rebuild (m16), Split keeps it for good.
- Maps: the country dropdown keeps showing the picked country (it goes back to "–" when the corners are edited or set from the map view).
- Places: the GeoNames pack dropdown is ordered by the shown name with the UI language's collation (Turkish rules in Turkish).
- Mobile: the top nav scrolls inside its own row at phone widths, so no screen is wider than the window (e2e checks every screen at 390 px, English and Turkish).
- Faces: a box you delete stays deleted. The photo remembers rejected boxes (turned with the photo when it is rotated) and detection after a rotation, a re-detect or a person deletion drops any new box that overlaps one. Migration 0008: `rejected_boxes` on photos.

## [v1.6.1] - 2026-12-11

### Changed

- Docs: the README is now the single user guide: badges, contents, quick start, configuration (`.env` keys, container environment, ports, volumes), scanners (eSCL, SANE USB, Epson Scan 2, resolution advice), the whole workflow, optional parts (model runner, worker container, offline places and maps), platform support, privacy and security (what goes online and when), updating, troubleshooting, development and third-party model licences. `docs/user-guide.md` is folded in and removed; `deploy/README.md` is a pointer to the README sections, and the links in `deploy/compose.yaml` and the Settings worker hint follow.

## [v1.6.0] - 2026-12-11

### Added

- Albums (m14): pick or create an album on the Scan page before scanning or importing; without one, photos go to the built-in **Default** album, which has no presets of its own and always uses the global settings (it cannot be renamed or deleted). An album can preset the scanner, resolution, colour mode, automatic colour correction and "Open Split when a scan is done"; for a scan the order is: the choice made for this scan, then the album's preset, then the scanner's preset, then the global setting. New Albums page (create, edit, delete; deleting an album moves its photos to Default and they keep their date and place). `GET/POST /api/albums`, `PATCH/DELETE /api/albums/{id}` (the Default album is `default`; 409 `album_builtin`), `album_id` on `POST /api/scans` and `POST /api/imports`. Migration 0007: `albums`, `album_id` on scans and photos, per-field `date_from_album`/`place_from_album` on photos, `auto_person_id` and `rejected` on photo faces.
- Album date and place (m14): an album's date and place fill only photos whose date or place is empty; a value entered on a photo always wins and is never overwritten. The photo remembers per field that a value came from its album, so changing the album's value changes it (exported photos are left as they were), and Review says "from the album" next to it.
- Move photos between albums (m14): in Review, the current photo or the ticked ones (`POST /api/albums/{id}/photos`). Only unfinished photos move (409 `photo_finished` for ready or exported ones, and then none moves); date and place that came from the old album are swapped for the new album's (or cleared), values entered on a photo stay, and nothing is processed again.
- Gallery (m14): finished photos (ready and exported) as they will be exported, filtered by album; click one for a large view. "Back to edit" under each puts a ready photo back to review (date, place, names and settings stay) and opens it in Review (`/review?photo=<id>`). `GET /api/photos` takes `status` more than once and `album`.
- Automatic face tags (m14): a found face whose best match reaches a confidence bar is tagged with that person automatically, marked "auto" in Review with one-click Confirm or "Not this person"; the person list changes it. Faces are tagged when they are found, and again whenever a person gains a named face (naming a face, confirming a tag, moving a sample on the People page): a background job ("Automatic face tags") tags still-unnamed faces on photos that are not exported yet whose best match is that person. "Not this person" is remembered for that face, so it is never guessed again. Default bar: the current "likely" suggestion bar; Settings, General, "Automatic face tags" turns it off or changes the bar (`GET/PUT /api/settings/auto_tag`, 422 `invalid_auto_tag_bar` below the model's threshold). A person is guessed at most once per photo. Unconfirmed automatic tags are never used as recognition samples, are not counted on the People page, and go with their photo at cleanup like unnamed faces; they are written to exported files like the names you set.

## [v1.5.0] - 2026-12-11

### Added

- Scanners in Settings (m13): a new Settings tab, Scanners, is the one place to add, name, edit and remove scanners. USB and driver scanners are listed under "Detected scanners" and added with one click; network (eSCL) scanners are added by address there (no longer on the Scan page). Several scanners can be kept, each with its own name and Scan page defaults (resolution, colour mode, automatic colour correction). `GET /api/scanners/detected`, `PATCH /api/scanners/{id}` (`name`, `presets`); `POST /api/scanners` also takes `{sane_device}`. Migration 0006: `presets` on scanners.
- After a scan, the Scan page opens Split for it (m13). Only while the Scan page is open: leaving during a scan still never interrupts it, and you are not pulled back. Settings, Workflow, "Open Split when a scan is done" (default on); `GET/PUT /api/settings/auto_split`. The scan job's payload carries the new scan's id (`scan_id`).
- Render versions (m13): every processed version of a photo is kept on the server (`photos/<id>/versions/<key>.jpg`, the key a hash of the master and every setting that changes the pixels), so switching a step back (colour off and on, a strength, a rotation, the dust fill) shows at once instead of waiting for a new render; the render job then only refreshes the image hashes and vector. At most the six newest versions per photo plus the current one are kept; once a photo is ready or exported and unchanged for 5 days (Settings, Workflow; `GET/PUT /api/settings/render_versions`), only its current version stays. Re-cutting a photo drops its versions; clearing an exported photo removes them with it. Pruning reads the render a photo points at inside the write lock, so that file is never deleted; a render that finds its photo cleaned up meanwhile removes what it wrote. Renders made before this version stay where they are until the photo is rendered again.
- Zoom and loupe in Review (m13): mouse wheel, pinch and drag-pan, zoom buttons and the `+`, `-`, `0` keys; a loupe (`L`) shows the full-resolution render at 100 % around the pointer or around a point the arrow keys move (the photo is focusable). `GET /api/photos/{id}/loupe?x=&y=&size=` crops the render (64 to 512 px, never the whole file to the browser; cached privately for 5 minutes); 409 `render_pending` until the render for the current settings exists. The browser asks once the pointer rests 100 ms and drops the request of an older point.
- Instant colour preview in Review (m13): while the strength or an Advanced slider moves, the processed side is drawn in the browser from the original preview and a colour table the server makes with the same code as the render (`POST /api/photos/{id}/colour/lut`, 49³ RGB bytes, nothing saved); strength is blended in the browser without a request. The global steps (levels, neutral balance, gamma, lightness and the colour shift) are not separable per channel, so the table is 3D, not three curves; it matches the saved render within a few levels at the clip points (tested). Local contrast, dust and straightening stay on the server and replace the preview when their render (often from the cache) arrives. The colour statistics of the photo being edited are kept in memory, so a slider move costs one parameter fit, not a read of the master.

### Changed

- The Scan page only picks a scanner (it remembers the last one in this browser); the scanner's defaults are filled in and can still be changed for one scan. The import box has its own colour choice.
- `GET /api/scanners` lists only the scanners added in Settings, with `model`, `device` and `presets`; USB scanners no longer appear (or vanish) by themselves. A USB scanner that comes back on another port (a new SANE device name) is never re-bound silently: the Scan page and `GET /api/scanners/{id}/options` answer 409 `scanner_device_missing`, and Settings, Scanners offers "Find it again" (`POST /api/scanners/{id}/rebind`, only when it is the one added scanner of its model that is missing and exactly one unadded device of that model is listed, else 409 `scanner_device_ambiguous`) or picking its device by hand (`PATCH` with `sane_device`). Scanners listed before this version stay added.

### Fixed

- Cleanup now also deletes a raw scan's screen preview (`scans/<id>.preview.jpg`) when the scan goes; before, it stayed behind.

## [v1.4.0] - 2026-12-11

### Added

- Worker container (m11), optional: the `worker` compose profile (`deploy/compose.yaml`, `compose.dev.yaml`) runs a second container from the same image (`python -m immascan_api.worker`, no ports, hardened like the app) that takes every job except scans, so a job that runs out of memory never takes the web UI down. Turn it on with `COMPOSE_PROFILES=worker` and `IMMASCAN_DISPATCH=worker` in `.env`; the default single container is unchanged (`IMMASCAN_DISPATCH=api`). Scans stay in the app container, which has the scanner. Both share `./data` (SQLite WAL, one host, local disk) and `./export`.
- Worker status: the worker touches `data/worker.heartbeat`, which its healthcheck and the app read. `GET /api/jobs` and `GET /api/platform` have `worker` (`up`, `down`, or null without a worker); the header says "worker not running" while jobs other than scans wait for it, and Settings > Platform support shows it.

### Changed

- Job ownership: a running job records the dispatcher run that holds it, and every dispatcher (`api`, `worker`) bumps a beat counter every 10 s. Another dispatcher puts a job back in the queue only after it has watched that beat stand still for 60 s on its own monotonic clock, so a clock step (no RTC on a Pi, NTP) never re-queues a live job; scans go back only by the app's hand. A dispatcher still re-queues its own leftovers at start, so after a crash or restart an interrupted job starts again at once. A late result from a run that lost its job is dropped, and scan, split, crop and import keep nothing from such a run. Migration 0005: `owner` on jobs, `dispatchers` table.
- Beats and job results retry for up to 30 s when SQLite reports "database is locked"; re-embedding faces commits each vector, so a slow model runner never holds the database.
- The worker stops claiming and exits (compose restarts it) once a newer app has migrated the database. Both compose services stop with a 30 s grace period.
- At start, a photo whose render is running (in a worker) no longer gets a second render queued.

## [v1.3.0] - 2026-12-11

### Added

- Near-duplicates (m10): every photo also gets an image embedding (DINOv2 ViT-S/14 with registers, Apache-2.0, an 8-bit ONNX export fetched at image build and pinned by sha256; CPU only). It finds a rescan the image hashes miss: turned (all four quarter turns are compared, so a rescan oriented wrongly still matches), cropped a little, recoloured or recompressed. Cosine 0.85 or more is a duplicate, 0.80 or more a possible duplicate. The hashes still run; the stronger signal wins. Nothing is ever deleted for you.
- The duplicate chip in Review says why: same image hash, similar picture, or both. `GET /api/photos/{id}` has `duplicate_reason` (`hash`, `embedding`, `both`).
- Export hashes keep the embedding, so a rescan of a photo exported earlier is caught too. Photos still in Review or Ready get their embedding at the next start (their render is queued again once).
- Migration 0004: `embedding` and `embedding_model` on photos and export hashes, `duplicate_reason` on photos. Each vector keeps its model id; vectors of different models are never compared.

## [v1.2.0] - 2026-12-10

### Added

- Scanner drivers (m12): Settings > Scanner drivers takes the official Epson Scan 2 files you download from Epson (drag and drop). Only files on a sha256 allowlist (`drivers_allowlist.json`, the 6.7.94.0 amd64 bundle and the source tarball to start) are kept, in `/data/drivers/files/`; anything else is refused. The page links to Epson's download page per platform, asks you to accept Epson's licence before the non-free plugin is used, and tells you to restart with `docker compose up -d`. API: `GET /api/drivers`, `POST /api/drivers/files`, `DELETE /api/drivers/files/{sha256}`, `PUT /api/drivers/licence`.
- Driver preparation image `immascan-drivers` (`docker/Dockerfile.drivers`, amd64 + arm64, no Epson files inside): a one-shot container that runs once the app is healthy, with no network and as uid 10001 whatever user the app runs as. It mounts only the uploads folder, read-only. amd64 unpacks the bundle's debs with `dpkg-deb -x` (no package scripts; the non-free plugin only after the licence is accepted), arm64 builds the SANE backend from Epson's source without the GUI (34 min under qemu; scanning on a real Pi is not verified yet). Files are hashed again against the allowlist; the result goes to the `drivers` named volume (`epsonscan2/{lib,share,libexec}` plus `manifest.json` and `prepare.log`), which the app mounts read-only at `/drivers`. Unchanged inputs, licence choice and image version mean no work, also after a failure: the page shows the end of the log and a "Retry preparation" button (`POST /api/drivers/retry`). The source build uses at most two compilers (Pi memory).
- Epson Scan 2 scanning: the app image carries links from the driver's fixed paths into `/drivers/epsonscan2/` and the `dll.d` entry (psmisc added; no Epson files). A new driver is picked up without restarting the app. USB scanners appear on the Scan page by themselves; Wi-Fi scanners by their IP address (Settings > Scanner drivers, LAN IPv4 only, `PUT /api/drivers/network`). Scans are full-bed, uncompressed 8-bit TIFF with the driver's JPEG transfer switched off (`--transfer-format=no`); a USB scan that fails with the known stall ("Unable to send data" or an I/O error) resets the device and is tried once more. The release workflow and `docker buildx bake` build and publish `immascan-drivers` too.
- Docs: Epson Scan 2 in the README support matrix (amd64 yes, verified on an L3350 over USB and Wi-Fi; arm64 pending), `deploy/README.md` (driver onboarding, USB passthrough) and the user guide.
- Platform page: the Epson Scan 2 driver status (absent, prepared version, or failed with the end of the log). `GET /api/platform` has it as `epsonscan2`.

### Fixed

- SANE discovery listed no scanner with a real `scanimage`: `-L` together with `-f` ignores the format, so the output was never parsed. Grayscale and Monochrome (Epson Scan 2's mode names) are understood. The platform page no longer counts a SANE backend whose library is missing.

## [v1.1.2] - 2026-12-10

### Security

- Scanner addresses (LAN mode) no longer accept the AWS IPv6 metadata range `fd00:ec2::/32`, which sits inside `fc00::/7`, or loopback and link-local addresses written as IPv4-mapped IPv6: the blocklist now applies in LAN mode too.
- GCE IPv6 metadata (`fd20:ce::/32`) is blocked as well.
- Export targets (FTP, FTPS, SFTP, SMB, Immich) refuse loopback, link-local, cloud-metadata, CGNAT and NAT64 destinations, when the target is saved and again on every connect (`invalid_config`). LAN and internet hosts still work. Immich requests connect to the checked address and never follow redirects; FTP and SFTP connect to the checked address too. SMB checks the name but lets the SMB client resolve it again.

## [v1.1.1] - 2026-12-10

### Changed

- Light theme uses the brand palette: paper background, ink text and indigo links. Every filled button is a primary action in carnelian with ink text, in both themes and PrimeReact's included (brand guide); before, there were rust, indigo and violet filled buttons. Other buttons are outlined, and destructive ones stay red. Carnelian also marks focus rings, active tabs and split/face boxes. Dark dialogs use indigo surfaces. Checkboxes, radios and sliders follow the theme.
- PrimeReact buttons share the plain buttons' font, weight and padding. "Test connection" on an export target is outlined, so it no longer competes with Save target. "Accept → Review" on Split is the primary action.
- Login and setup show the ImmaScan logo, with the language switch at the top right. EN/TR is a joined toggle, and pressed toggles get a tint as well as the underline.
- Review: the photo is the hero. It is sized to the window height and centred in the free width, and it stays in view while one side panel (Faces, colour, dust, date, place, description, Ready) scrolls. To review / Ready, Previous / Next, the position and rotate share one toolbar above the photo; before, Previous / Next were below the fold at 1440×900. The map button reads "Pick on map".
- Content screens (Scan, People, Export, Jobs, Settings) use one centred column of at most 60rem, with each section in a card. Scanner and Import sit side by side, as do Targets and Photos to export. Tables fill the column.
- Settings has tabs (General, Places, Maps, Platform support) on every settings page, replacing the bullet list and the back links.

### Fixed

- Forms outside login and setup no longer sit centred mid-page (Add target, map region, Nominatim). Inline forms (add person, edit person, new person in the face panel) stay on one row instead of wrapping.
- Selects and text fields stop at a readable width instead of spanning the whole window. Checkbox and radio labels sit beside their box (online map tiles, model choice), and long help text wraps at a readable line length.
- Review: the photo column no longer leaves a wide gap before the Faces panel, and the empty space under the date field is gone. Multi-line notes (the map tiles notice, "No date yet") get a box instead of a squashed pill.
- Native inputs in the light theme have the same soft border as in the dark theme instead of the browser's black one. PrimeReact inputs and buttons show a single focus ring. The delete confirmation dialog is no wider than 32rem.
- "1 samples" now reads "1 sample" on a person's page.

## [v1.1.0] - 2026-12-10

### Added

- Orientation model (m09): our own photo orientation classifier (`orientation-v1.onnx`, MobileNetV3-Small fine-tuned on 50,985 CC BY 2.0 Open Images photos with a simulated old-print look; model card and per-image attribution in `models/orientation/`, training code in `tools/orientation/`, dev only). It orients photos without clear faces: the four quarter turns are averaged, and below p 0.9 the photo is "orientation unsure"; clear faces still decide, and a confident classifier at odds with them marks the photo unsure. Held-out: 90.2 % top-1 (88.4 % with the old-print look), short of the 95 % target; about 0.5 % of photos get a confident wrong turn and about a third are flagged unsure (`reports/20261210_1405_orientation-model/`). sha256-pinned; fetched at image build and by `scripts/dev_models.sh` from the `orientation-v1` release asset, skipped while that is unpublished (faces only then).

### Changed

- `IMMASCAN_WEIGHTS_DIR`, when set, is the only place weights are looked up (the dev cache is used only when it is unset).

## [v1.0.0] - 2026-12-10

### Added

- Release polish (m07): batch "mark ready" / "back to review" for the photos ticked in the Review batch panel.
- Dark mode, following the system setting: PrimeReact's dark theme under a media query, brand night, lavender, teal and carnelian, the dark lockup in the header.
- Jobs screen (it was still a placeholder): newest jobs with kind, status, time, the translated reason of a failed one and a Retry button; `worker_crashed` and `unknown_kind` have messages.
- End-to-end tests outside the gate (`bun run e2e` in `apps/web`, Playwright with system Chrome): the whole flow on a synthetic page (setup, import, split, review, ready, folder export, then a real exiftool read-back) and an axe (WCAG 2 A/AA) pass over every screen in the light and the dark scheme.
- `scripts/smoke.py IMAGE [platform]`: starts a built image read-only with its hardening flags and drives health, setup, import, split, ready and a folder export through the API. Run on the amd64 image and on the arm64 image under qemu.
- User guide (`docs/user-guide.md`: scanning tips with a dark sheet and 600 dpi, the whole workflow, troubleshooting); README with screenshots (synthetic page, public-domain portraits, sources in `docs/screenshots/SOURCES.md`), models table, privacy note (GDPR and KVKK) and a quick start from the published image.
- New development dependencies in `apps/web`: `@playwright/test` (Apache-2.0) and `@axe-core/playwright` (Apache-2.0, pulls axe-core, MPL-2.0); neither is shipped in the image.

- Colour correction is optional: Settings has "Correct faded photos automatically" (default off, so originals are kept) and the Scan page can override it for one scan or import (`scans.auto_colour`, migration 0003; `PUT /api/settings/auto_colour`, `auto_colour` on `POST /api/scans` and `POST /api/imports`). The per-photo switch in Review stays; the earlier default ("on when the print looks faded") now applies only when the setting or the scan choice is on.
- Review has an Advanced colour section (collapsed): black and white point, neutral balance, red/green/blue gamma, LAB lightness levels and the local-contrast clip limit, each starting at the value worked out for the photo (`GET /api/photos/{id}/colour/auto`), overridable, with "Auto" per step and "Reset to automatic". Stored in the photo's colour JSON (`advanced`, validated ranges, unknown fields refused) and rendered by the job as before.
- Header indicator on every page: how many jobs are running (a scan keeps running server-side whenever you move around) with a link to Jobs; the Scan page shows a running scan or import again when you return.
- Maps: choose a country for an offline region (Natural Earth boxes, public domain, `apps/web/src/gazetteer`), besides drawing or typing coordinates; the Places text says packs exist for any country. A first-time note on the map picker says that online tiles come from OpenFreeMap, with a link to switch them off.

- Online place search: Settings, Places has the checkbox "Use online place search (Nominatim)" (off by default; offline GeoNames stays the default path) and the server address is prefilled with the public Nominatim server and editable (`/api/geo/config` now holds `nominatim_url` and `nominatim_enabled`; an install that had saved a URL keeps it and counts as enabled). The public server's policy is respected as before and stated next to the checkbox: an identifying `ImmaScan/<version>` user agent without personal data, one request per second, searches only on Enter or the button, never while typing.

### Changed

- `GET /api/scans/{id}/rects` also returns `busy` (a split or crop job is still waiting or running); the Split screen refreshes itself and disables its actions until it ends. Before, a scan opened right after its import showed "No photos found" and never updated.
- Button colours meet WCAG AA contrast in the light theme (brand indigo for PrimeReact buttons, darker red for danger).
- Both compose files mount `./export` at `/export`, which "Folder" export targets need (the read-only container had no writable export folder); the install guide creates it.

- `compose.dev.yaml` for local development servers (builds both images from the working tree, project `immascan-dev`, port 8480, same hardening as production, model runner included); `deploy/compose.yaml` is unchanged.
- Settings, Models: the Runner URL field explains what to type (`http://model-insightface:8471` with the compose example); a compose service name on the docker network is covered by a test.
- Maps: choosing a country also names the offline region (country name in the UI language) unless you typed a name yourself since the last pick.

### Upgrading

- Folder export targets need `./export` (mounted at `/export`). The updater now creates it; if Docker created it as root, run `mkdir -p export && sudo chown 10001:10001 export` (or your `user:` uid).

### Fixed

- Offline map regions: the size estimate and the download failed on the real Protomaps planet build with `archive_too_large`: the header's `leaf_directory_length` is all leaf directories together (~350 MB there), not one blob, and was compared with the 16 MiB cap meant for a single one. Only the root and metadata lengths are checked up front now; every leaf read stays capped (16 MiB stored, 64 MiB inflated) and one extract reads at most 1 GiB of directories. Checked against the 20261209 planet build: Türkiye at zoom 12 is estimated at 27,012 tiles, about 230 MB; a Bursa-sized region at zoom 10 downloaded in 15 s (14 tiles, 1.1 MB).
- Settings, Maps: "Use visible area" did nothing until the map had been moved (the area was only reported on `moveend`), and a zoomed-out view gave longitudes past ±180 that the API refuses; the area is reported when the map loads and clamped to what the API accepts.
- The image had no favicon, app icon, manifest or header logos: `.dockerignore` left `apps/web/public` out of the build context. It is included now, and `scripts/smoke.py` fails if any of those files is not served.
- A render job could overwrite a rotation made while it was finishing (it now takes the write lock before its last check).
- Jobs: Retry is refused for split and crop jobs (`job_not_retryable`) and hidden for them: replaying an old one would re-cut the scan from stale boxes and drop the photos made since. Unexpected job failures are logged with kind and id.
- A scan's split job is queued together with its row, so the Split page never sees a scan with neither boxes nor a job; box edits are ignored while a split runs; the Review batch selection is cleared when the view changes.
- The in-process SFTP server used by the export tests no longer raises an unhandled thread exception when a client only pins the host key.

## [v0.8.0] - 2026-12-10

### Added

- Restore (m03): every photo is rendered from its master and stored settings in a job (`render.jpg`, re-made whenever rotation, colour or dust settings change or the photo is re-cut); until then the image is built on request, so exports and previews always match the settings. The Review compare shows the master against the processed photo.
- Colour restoration with a strength slider and an optional local-contrast (CLAHE on L) switch, on by default only for prints that look faded (channel end points drifted apart with no true black left, or a yellowed paper border); unfaded, toned (sepia, B&W), low-key and high-key prints keep their look unless the user turns it on: per-channel percentile stretch, a paper border made neutral white, per-channel gamma for a strong midtone cast, LAB levels. Statistics come from a ~1 Mpx copy without the paper border and caption. Turned on for an unfaded print the change is mostly contrast (mean ΔE ≈ 5 on the reference prints); toned (sepia) prints come out neutral grey.
- Dust and scratch removal, opt-in per photo: a detection job draws a mask of isolated grey specks and hairs (texture, edges, coloured detail and the paper border/caption left out), Review shows it over the photo for brushing and approval, and only an approved mask is filled: Telea for specks and hairs, MI-GAN (MIT, sha256-pinned ONNX fetched at image build, not kept in git; `scripts/dev_models.sh` for development, Telea when it is absent) for thicker defects. Nothing outside the mask changes. The mask brush works with mouse, touch or keyboard (arrows, Space, + and −). API: `PATCH /api/photos/{id}` `colour`/`dust`, `GET`/`PUT /api/photos/{id}/dustmask`.
- Ready: `PATCH /api/photos/{id}` and the batch PATCH take `status: review | ready` (never out of exported, only for a cut photo, never blocked by a missing date, place or names); Review has a "Ready ✓" button (Ctrl+Enter) and a To review / Ready switch, so photos can go to Export from the UI.
- The dust mask editor has its own before/after slider and hold `\` to see the original.
- Duplicate warning: pHash + dHash of the oriented render against photos still in ImmaScan and the hashes of exported ones; "duplicate" (pHash ≤ 6 with dHash ≤ 10) or "possible duplicate" (≤ 12) chip in Review, with compare for a photo still here. Never deletes.

### Changed

- Master crops are tiled TIFFs: rendering a rotated 35 Mpx photo needs about 0.4 GB instead of 1.2 GB.
- New dependency: onnxruntime (MIT).
- Exports hash the file they send when a photo has no hash yet, so a photo exported before its render finished is still caught as a duplicate later.
- At start, only photos in review or ready without a render get one queued (not exported ones, not ones whose last render failed).

## [v0.7.0] - 2026-12-10

### Added

- Faces (m05): YuNet finds faces on the oriented photo in a job after every cut, rotation fix and re-detect request; each face gets a 112 px aligned crop (kept under `faces/`) and an SFace embedding (Apache-2.0, sha256-pinned, ships in the image) stored with its model id. Boxes can be added, moved and deleted by pointer or keyboard; they follow rotation.
- People: name, note and birth year; assign, confirm and clear names; life stage suggested from birth year and photo year (thresholds in the `stage_thresholds` setting, default 13 and 26); suggestions rank people by their best sample (cosine, per-model threshold, "likely" and "maybe"). People screen with samples by stage, move and delete.
- Erasure: deleting a person or a sample removes crops and embeddings; Settings has "Delete all face data" (people stay). Removing a photo or its box drops samples nobody named.
- Models: model-runner image serves one registry entry (`IMMASCAN_MODEL`), downloads its weights only after `IMMASCAN_ACCEPT_LICENCE=true`, checks sha256, never ships them; first entry is InsightFace buffalo_l (non-commercial licence shown in `/info` and Settings). Settings > Models lists built-ins and runners with health and licence, registers runner URLs (LAN only), switches the active embedder and re-embeds every stored crop; old vectors stay.
- Settings > General: editable life-stage ages (`GET`/`PUT /api/settings/stage_thresholds`). A new name recomputes the stage; clearing it resets it.
- Export carries named faces: MWG-RS regions on the oriented image, `PersonInImage`, `People|name` / `People/name` keywords (m04's writer); the export option `strip_faces` (checkbox on the Export screen) leaves all of it out. Stage suggestions use the photo's date from m04.
- API: `/api/photos/{id}/faces`, `/api/faces/{id}`, `/api/faces/{id}/suggestions`, `/api/people`, `/api/samples`, `/api/faces-data`, `/api/models`, `/api/settings/embedder`.

### Changed

- SQLite runs with `secure_delete`, so erased face vectors are overwritten on disk. Cleanup removes a photo's unnamed face samples with it (named ones stay). Re-detection after a re-crop hands a named sample its new box. SFace's and YuNet's licence texts ship next to the weights. Runner ids must match `[a-z0-9][a-z0-9_.-]{0,63}`.
- SFace is not in the repo: the image build fetches it (sha256-checked) and `scripts/dev_models.sh` puts it in `~/.cache/immascan/models` for development; face tests skip without it.

### Fixed

- The outbound address guard also judges IPv4 hidden in IPv6 (mapped, 6to4, Teredo) and refuses CGNAT 100.64.0.0/10 and NAT64 prefixes.
- PMTiles directories with more than one gzip member are refused (the extra member would have been inflated without the size cap).

## [v0.6.1] - 2026-12-10

### Fixed

- Outbound requests to configured URLs (map tile source, Nominatim, GeoNames download) are guarded like scanners: http(s) only, the host is resolved once per request and the connection goes to that checked address, loopback, link-local (cloud metadata), unspecified, multicast and reserved addresses are refused (LAN servers stay allowed), redirects are refused (GeoNames: followed but every hop checked), and a bad URL is rejected when saved (`422`).
- Remote PMTiles archives can no longer exhaust memory: root, leaf directory and metadata lengths are capped at 16 MiB, a tile at 8 MiB, response bodies are read against the requested length and decompressed directories and metadata are capped at 64 MiB (`archive_too_large`).

## [v0.6.0] - 2026-12-10

### Added

- Metadata (m04): fuzzy dates (exact, month, year, season, decade, range, circa; EN and TR input with a live preview), place (typed offline search over GeoNames packs, favourites, optional Nominatim on an explicit search, map picker), description; single and batch edit (`PATCH /api/photos/{id}`, `PATCH /api/photos`); the empty-date reminder flag `date_missing` in every photo payload. Review screen has the metadata panel and a batch selection.
- Settings: Places (GeoNames country and city packs, favourites, Nominatim URL) and Maps (online tiles on or off, offline regions extracted from a PMTiles archive by bbox and zoom, served with range requests).
- Exports are tagged with exiftool: `DateTimeOriginal` for exact dates, partial XMP dates for month and year, a keyword for seasons, decades, ranges and circa dates, GPS and place names, description (EXIF, XMP, IPTC), keywords (`ImmaScan`, people) in IPTC, XMP and the digiKam and Lightroom hierarchies, face regions and `CreatorTool`. A tagging failure fails that export (`metadata_failed`).

### Changed

- `PATCH /api/photos/{id}` takes rotation and the metadata fields in one request; unknown fields are rejected.
- Export tests need exiftool on the PATH (the image has it).

## [v0.5.0] - 2026-12-10

### Added

- Split and crop (m02): every saved scan or import is split into photos in a job after its preview. Classical detector on the preview (lid colour from the page margin, colour mask closed by edges so white-bordered prints on a white lid and lid-coloured sky still count), touching prints separated along straight gutters on a ~200 dpi copy of their region; deskew from a refined rectangle; master crops cut once from full resolution with pyvips (TIFF at the source's bit depth, EXIF orientation ignored).
- Orientation: YuNet face detector (MIT, sha256-pinned, ships in the image) votes over the 4 rotations; no faces or no clear winner marks the photo "orientation unsure". Rotation is stored, never applied to the master.
- API: `POST /api/scans/{id}/detect`, `GET`/`PUT /api/scans/{id}/rects` (re-crop job; edited boxes keep their photo rows, unchanged ones are not cut again, re-detect keeps photos it still matches), `GET /api/photos`, `GET`/`PATCH /api/photos/{id}` (rotation), `GET /api/photos/{id}/image?variant=preview|original|render`.
- Split screen (draggable, resizable, rotatable boxes, add, delete, re-detect, accept; keyboard operable) and Review screen (before/after compare with split slider and hold `\`, previous/next, rotate buttons, orientation-unsure chip), EN and TR.

### Changed

- Exports carry the photo's rotation: `export_file` encodes the shared `imaging.render` (master + rotation, 8-bit sRGB) until a render file exists.
- One image-open helper for scans, imports and crops: magic bytes first, only the JPEG, PNG and TIFF loaders unblocked in libvips, operation cache off so re-cut files are never served stale.

## [v0.4.0] - 2026-12-10

### Added

- Export (m06): targets for a local folder (confined to `IMMASCAN_EXPORT_ROOT`), SMB, FTP/FTPS, SFTP and Immich; credentials are encrypted at rest with `secret.key` and write-only in the API; SFTP host keys are pinned on first use and shown in the UI; changing a target's server needs the secret again.
- Export jobs with per-photo status, retry, filename template (date, place, sequence), optional lossless master; Export screen with targets, photo choice, options and progress; Immich face-import hint.
- Cleanup after export: policies `auto`, `manual`, `after_days` (daily pass) and "Clear exported" with confirmation; people, face samples, embeddings, export hashes and places are kept.

### Changed

- Settings page lists the Platform page and the cleanup policy.

## [v0.3.0] - 2026-12-10

### Added

- Full data model (migration 0002): scanners, scans, photos, places, people, face samples and embeddings, photo faces, export targets, exports, export hashes, GeoNames (FTS5), tile regions, models.
- Scanning: a direct eSCL client for network scanners (HTTPS, best JPEG quality the device offers, full platen, jobs always finished, LAN-only addresses pinned against DNS rebinding, hardened XML and size limits) and SANE (`scanimage`) for USB and other devices; scanner registry API with a per-device self-signed certificate opt-in; scan jobs that store the bytes as received.
- File import (JPEG, PNG, TIFF): magic-byte check, size and 200 Mpx limits, untrusted libvips loaders blocked; previews built in the worker.
- Scan page (scanner picker, add by URL, resolution and mode, progress, drop zone, recent scans) and Settings → Platform support, with the support matrix in the README.
- Probe report for the Epson L3350 (Wi-Fi eSCL up to 1200 dpi, JPEG only; USB not supported by free SANE backends or epsonscan2 6.7.80).

### Changed

- The image uses the pyvips binary wheel (LGPL libvips) instead of Debian's libvips package.

## [v0.2.2] - 2026-12-10

### Added

- `scripts/leak_scan.py` leak guard in the gate: secrets, e-mail addresses, home paths, LAN addresses and the personal lists (`~/.claude/leak-strings.txt`, git-ignored `.leak-scan-personal.txt`) over the working tree, or with `--range A..B` over the lines a push adds.
- Brand kit wired into the app: favicon, Apple touch icon and PWA manifest, the lockup in the header, brand indigo as the PrimeReact primary colour; logo and tagline in the README.

## [v0.2.1] - 2026-12-10

### Added

- Brand kit in `docs/brand/`: brand guide (EN/TR), ready-made copy, an AI brief with prompt templates, `brand.json`, the logo (icon, glyphs, wordmarks, lockups, PNG sizes, favicon), social cards, palette and colour tokens; `scripts/brand_assets.py` regenerates the images.

## [v0.2.0] - 2026-12-10

### Added

- Release workflow: a `v*` tag builds both images natively on amd64 and arm64 and publishes them to GHCR (`vX.Y.Z`, `X.Y`, `dev`); promoting a release to `main` also tags it `latest`.
- Deploy kit in `deploy/`: a compose file for the published image (also shipped inside the core image at `/app/deploy/compose.yaml`), `immascan-update.sh` that updates image and compose file together, systemd user timer units for a daily update, and an install guide.

### Changed

- The repository is public; release images are public on GHCR (`ghcr.io/birkanozer/immascan`, `ghcr.io/birkanozer/immascan-model`).

## [v0.1.0] - 2026-12-10

### Added

- uv workspace with the FastAPI API skeleton (health, problem+json errors, settings from `IMMASCAN_*`), the model-runner skeleton and a fixture guard.
- SQLite (WAL) with Alembic migrations on startup and a process-pool job dispatcher.
- Password setup and login with a signed session cookie (revoked on logout via a session generation bound to the password hash), CSRF header, login rate limit and `GET /api/session`; every other `/api/*` route requires a session.
- Jobs API: `GET /api/jobs` (cursor pagination), `GET /api/jobs/{id}`, `POST /api/jobs/{id}/retry`.
- Next.js static-export web shell with English and Turkish UI, setup and login pages, and navigation placeholders; the API serves it at `/`.
- Multi-arch (amd64, arm64) container images for the core and the model runner, a bake file and a hardened `compose.yaml` example; `IMMASCAN_TRUSTED_PROXIES` for the Secure session cookie behind a proxy.
- Per-component `CLAUDE.md`, README quick start, `CONTRIBUTING.md` with the contributor licence agreement.
