# m41 Output format per album and scan, and the scanner's connection in plain view

Approved by the user in chat, 2026-12-31.

**Problem.** Over USB (Epson Scan 2) a scan is always lossless TIFF; over Wi-Fi (eSCL) the same Epson L3350 gives JPEG only.
The app falls back from USB to Wi-Fi when USB is not reachable, and the Scan page does not say so before the scan. The
file format of the export can only be chosen per send, as JPEG or TIFF.

**What the user gets**
- **Output format** (JPEG, TIFF, PNG): a default per album (Albums page), and a choice per scan (Scan page) that starts at
  "as the album". Nothing chosen: JPEG, as before. The Export page starts at "as set for the album or scan" and can still
  force one format for a send. Files imported on the Scan page follow their album.
- **No silent loss:** with TIFF or PNG in effect, a scanner that has a lossless way is not scanned over a JPEG-only way:
  the scan stops with `scanner_lossless_unavailable`. A scanner that only ever gives JPEG scans as before (with the note).
- **Connection:** the Scan page shows which way answers now (checked live), and which better way did not. Every finished
  scan and every row of the recent scans says which way it went, its file type, and whether it was a fallback.

**Rules**
- Format of a photo: its scan's choice, else its album's (where the photo is now), else JPEG. Fixed on the `exports` row
  when the send is started, so a retry sends the same format.
- A disc photo that was not changed still goes out as its original file; videos have no format.
- `/scanners/{id}/options` still never contacts an eSCL device; the live check is an endpoint of its own.
- The stored scan and the master do not change: bytes as received, tiled TIFF.

**Out of scope:** forcing one way for a scan; a format choice in the import panel; a format preset for the Default album.
