# ImmaScan user guide

From a shoebox of prints to tagged files in your archive. Install first: [README](../README.md) and [deploy/README.md](../deploy/README.md).

## Scanning tips

- **Put a dark sheet over the prints.** Black card or a dark cloth on top, instead of the white lid. Prints with white borders (or sky) then stand out clearly, and ImmaScan finds their edges without guessing. Without it, white borders on a white lid still work most of the time, but touching or low-contrast prints need more manual fixing.
- **Leave gaps.** About a centimetre between prints, and a few millimetres from the glass edge. Touching prints are separated along their gutter, but a gap is always safer.
- **Resolution.** 600 dpi for prints up to about 10 × 15 cm, 300 dpi for larger ones or when the scanner or the Pi is slow. Higher is rarely worth it: old prints hold little detail beyond 600 dpi, and a full A4 page at 1200 dpi needs a lot of memory.
- **Colour, not grayscale**, even for black-and-white prints: paper tone and fading are information the restoration uses.
- **Clean the glass** and the prints (a blower, then a soft brush). Dust you remove now is dust you do not have to repair later.
- Scanner support: network scanners that speak eSCL work from every platform; USB needs Linux and a free SANE driver. Some Epson scanners (for example the EcoTank L3350 over USB) need Epson's own driver: download Epson Scan 2 from Epson, add the file under Settings, Scanner drivers, accept Epson's licence if you want Wi-Fi scanning, and run `docker compose up -d`; the scanner then appears under Settings, Scanners (a Wi-Fi one after you add its IP address under Scanner drivers), where you add it. The support matrix and what your install detects is under Settings, Platform support.
- No scanner at hand? Import JPEG, PNG or TIFF files on the Scan page (drop them in the box). A scan from any other tool goes through the same steps.

## The workflow

**Scanners** (Settings, Scanners). Add each scanner once: scanners on USB or behind a prepared driver are listed under "Detected scanners", network (eSCL) scanners are added by their address. Give each a name and its defaults for resolution, colour mode and automatic colour correction. A USB scanner plugged into another port shows "Scanner not found" there: press "Find it again" or pick its device from the list.

**Albums** (Scan, Albums). Optionally pick or create an album at the top of the Scan page before you scan or import; otherwise photos go to the **Default** album, which always uses the global settings. On the Albums page an album can preset the scanner, resolution, colour mode, automatic colour correction and whether Split opens after a scan; anything it leaves unset follows the scanner's defaults and then Settings, and anything you change on the Scan page wins for that scan. An album's date and place fill only photos whose date or place is empty: a value you type on a photo is never overwritten, while values that came from the album follow it when you change it (exported photos stay as they were). In Review you can move the photo, or the ticked photos, to another album while they are still in review; values from the old album are swapped for the new album's, yours stay, and nothing is processed again. Deleting an album moves its photos to Default with their dates and places.

**1. Scan or import** (Scan). Pick the scanner (the page remembers the last one); its defaults are filled in and can be changed for this scan. Press Scan. A scan keeps running when you open another page: the header shows how many jobs are running, and the Scan page shows a running scan again when you come back. The raw scan is kept as received until all its photos are exported, so you can always go back and re-cut. When the scan finishes, ImmaScan finds the prints in a background job (see Jobs). If the Scan page is still open, it then opens Split for that scan (turn this off under Settings, Workflow).

**2. Split** (Scan, recent scans, Split). Boxes show what was found. Drag a box to move it, a corner to resize it, the round handle to rotate it; with the keyboard Tab to a box, arrows move, Shift+arrows resize, `[` and `]` rotate, Delete removes. "Add box" adds a missed print, "Re-detect" starts over (it asks first). **Accept → Review** cuts the photos from the full-resolution scan. You can come back from Review ("Edit split") and re-cut: photos you did not touch are not cut again.

**3. Review** (Review). One photo at a time, Previous/Next or the arrow keys.
- **Orientation.** `[` and `]` (or the buttons) rotate by 90°. A "Orientation unsure" chip means no face voted clearly; check those.
- **Compare.** The slider compares the original crop with the processed photo; hold `\` to see the original.
- **Zoom and loupe.** Zoom with the mouse wheel, a two-finger pinch, the + and − buttons or the `+`/`-` keys; drag to move around while zoomed, `0` or Fit shows the whole photo. The loupe (`L` or its button) shows the processed photo at full resolution around the pointer; with the photo focused (Tab), the arrow keys move the loupe point. It appears once the photo is processed.
- **Colour.** "Restore colour" evens out fading and colour casts; strength is a slider. By default ImmaScan keeps your photos as scanned: turn it on per photo here, or let it decide for new photos with "Correct faded photos automatically" in Settings (on that setting it switches on only for prints that look faded; sepia and black-and-white prints keep their tone). The Scan page can override the setting for one scan or import. "Local contrast" adds more punch. Every processed version is kept for a while, so switching a setting back shows at once (Settings, Workflow says how long a finished photo keeps them; default 5 days). **Advanced** (collapsed) shows every step of the restoration with the value worked out for this photo: black and white point, neutral balance, red/green/blue midtones, lightness levels and the local-contrast limit. Move a slider to override that step, press Auto to hand it back, or "Reset to automatic" for all. While a colour slider moves, the processed side follows at once in the browser; local contrast and dust removal show when the photo has been processed.
- **Dust and scratches.** Off by default. Turn it on, ImmaScan draws a mask of specks and hairs, you look at it, brush away or add areas (mouse, touch or keyboard) and save and approve. Only the approved mask is filled; nothing outside it changes.
- **Duplicates.** A chip warns when a photo looks like one you already have (here or exported earlier) and says why: the same image hash, or a similar picture, which also catches a rescan that is turned, cropped a little or recoloured. Nothing is deleted for you.
- Everything above is stored as settings and re-rendered from the master crop; undoing is just changing the setting.

**4. Date and place** (the panel next to the photo). Type a date the way you would say it: `1975`, `summer 1975`, `12.06.1975`, `1970s`, `c. 1960`, in English or Turkish; the line below shows how it was understood. Exact dates, months and years become real date tags; seasons, decades, ranges and "circa" are written as a keyword, so no precision is invented. Places come from GeoNames packs you install under Settings, Places (typing searches offline), from favourites, from the map picker, or from Nominatim if you turn it on. Several photos from the same afternoon: tick them under "Edit several photos at once" and set the fields together (only fields you change are applied).

**5. People** (the face panel in Review, and People). Faces are found automatically; click a box to name it, or press F to add one by hand; boxes can be moved, resized and deleted. Give a person a birth year and each photo's date gives a life stage (childhood, youth, adulthood; the ages are in Settings). Once a few faces are named, the others are suggested ("likely", "maybe"). A clear match ("likely" or better; Settings, General, "Automatic face tags" changes the bar or turns it off) is tagged automatically and marked "auto", both when a face is found and right after you name someone (their other photos that are not exported yet are searched in the background): press Confirm, "Not this person" (remembered for that face), or pick another person. Only names you set or confirm are used to recognise faces; automatic tags are written on export like the others. For harder cases there is an optional model with a non-commercial licence (README, Models): start the `model-insightface` service from `deploy/README.md` with `IMMASCAN_ACCEPT_LICENCE` set to `true` after reading its licence, then add the runner in Settings, Models, "Runner URL": `http://model-insightface:8471` with the compose example (the service name works on the compose network), or `http://HOST-IP:8471` for a runner elsewhere on your LAN, and switch the active model there. Face data can be erased at any time (README, Privacy).

**6. Ready** (Review). **Ready ✓** (Ctrl+Enter) moves the photo to Export; it never waits for a date, place or names. You can also tick several photos in the batch panel and mark them ready together. "Ready" in the view switch lists them again, and "Back to review" undoes it. The **Gallery** shows ready and exported photos as they will be sent, by album; click one to see it large, and "Back to edit" under a ready photo opens it in Review again (exported photos stay as they were sent).

**7. Export** (Export). Add a target once:
- *Folder*: a folder below the export folder you mounted (`./export` in the compose file).
- *SMB share*, *FTP / FTPS*, *SFTP* (the host key is pinned on first connect and shown), *Immich* (server URL and API key; enable face import in Immich if you want the names).
Passwords and keys are stored encrypted and are never shown again. "Test connection" checks the target. Then choose photos (ready ones are preselected), JPEG quality, whether to also send the lossless master, and whether to leave out face regions and names, and press Export. Each photo has its own status and failed ones can be retried. A photo only counts as exported when the target confirms it.

**8. Cleanup.** The policy under Export, Cleanup after export decides what happens to exported photos and their raw scans: delete right after a confirmed export, keep until you clear them, or delete some days later. People, named face samples and duplicate hashes always stay.

## Where things are

- **Jobs** lists background work (splitting, rendering, faces, exports) with its status. A failed job shows what went wrong and a Retry button.
- **Settings**: life-stage ages and face data on the main page, Models, Places, Maps (online tiles; offline regions by country, drawn area or coordinates), Platform support. Cleanup after export is on the Export page.
- **Language** (EN/TR) in the header; dark mode follows your system.

## When something looks wrong

- *Prints merged or missed*: fix the boxes in Split, or rescan with a dark sheet and gaps.
- *Photo upside down*: rotate it in Review; the guess is only a vote of the faces found.
- *Export failed*: Jobs and the Export progress list show a translated reason (target unreachable, wrong password, folder not writable, ...). Fix it and press "Retry failed".
- *"Cannot write to the target folder."*: the `./export` folder must be writable by the container user (uid 10001, or the user you set in `compose.override.yaml`).
- *No scanner added*: add one under Settings, Scanners (detected USB scanners, or a network scanner by its address), or see Settings, Platform support for what this install can reach. For an Epson scanner that needs Epson Scan 2, Settings, Scanner drivers shows whether the driver is prepared and, if preparing it failed, the end of its log.
