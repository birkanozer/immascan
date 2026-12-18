# m32-review-debug — orientation debug log, pinned-look fix, roomier mobile Review, fixes

User request 2026-12-18 (translated): a Debug setting in Settings, off by default; when on it records orientation predictions and whether they were accepted, as much data as possible without the images. A pinned look must not change when "keep the print's tone" changes afterwards. The tool row is good; no preset thumbnails. Strong cast / Dark: the user tests and reports later. On the user's phone (iPhone Pro Max, 430 px wide) the settings under the photo get too little room; smaller phones are worse: rework. Plus the open Fixes. One milestone, then main and lab-immascan.

## Tasks (three parallel tracks, each in its own worktree)
- t01 (track A, web Review): pinned look A frozen at pin time (keep_tone resolved into the pin; no later setting change alters A); test.
- t02 (track A, web Review): mobile Review layout: more room for the settings panel on 430/390/375 px wide phones (photo share, compare bar/labels, tool row, bottom bar); Playwright checks at 430x932, 390x844, 375x667 (panel visible height floor), axe, EN/TR, light/dark.
- t03 (track B, API + Settings): Debug setting (off by default): orientation prediction log (no images): photo id, model and id, per-turn scores, chosen turn, unsure, ms, face vote, deskew, page/photo size, scanner/import source; acceptance: whether the user later rotated the photo (and to what) or marked it ready unchanged; export CSV/JSON from Settings; clear button; nothing logged while off.
- t04 (track B): orientation benchmark fixes (BACKLOG Fixes, v1.24.0 nits).
- t05 (track C, tests): gate speed: --dist load or split test_restore.py; n0 vs n6 counts equal.
- t06: docs: tool row signed off, thumbnails dropped, presets look waits on the user.

## Rulings
- Debug log stays on the server (DB), never leaves it except by the user's export; it holds no pixels.
