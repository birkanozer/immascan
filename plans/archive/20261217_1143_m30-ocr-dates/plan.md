# m30-ocr-dates — printed date/place text on borders

Branch `feature/m30-ocr-dates` from dev at v1.22.0. Unattended milestone (user-approved, night run): the
agent makes the rulings below and records them; the user reviews at milestone exit. Spike numbers:
[spike.md](spike.md).

## Tasks

- [x] t01 Spike: permissive OCR on CPU (PP-OCRv3 en vs v4 det vs Tesseract), synthetic lab prints with hard
  negatives, measured on a fresh 1000-print set; decision: ship (spike.md).
- [x] t02 `ocr.py`: weights pinned by sha256, master read at 1600 px (pyvips), four border bands, DB boxes,
  CTC read both ways up, border-depth check, date parser (EN/TR months, day first, look-alikes), one hint
  per print; job `photo_ocr` (no-op without weights; skips a photo cut again meanwhile).
- [x] t03 Data and API: `photos.printed` (migration 0014) = `{lines, date, date_line}`; cleared by a new cut,
  which queues the job; `PhotoOut.printed`; `PATCH /api/photos/{id}` `printed_dismissed: true` drops it.
- [x] t04 Jobs: `jobs.LOW` kinds (`photo_ocr`) are claimed after every other queued job.
- [x] t05 Weights: Dockerfile `weights` stage, `scripts/dev_models.sh`, `weights/SOURCES.md`, PaddleOCR
  LICENSE beside the files; conftest hides them from tests by default.
- [x] t06 Web: Review > Details shows "Printed on the print: JUN 74 → June 1974" with **Use this date**
  (the date field's own save: queue, Undo, album flag) and **Dismiss printed text**; other printed words
  are buttons that type them into the place search; Jobs kind label; EN/TR.
- [x] t07 Tests: parser table, hint rules, border depth, API (hint shown, never written, dismiss, re-cut),
  low-priority claim, real-weights read in all four turns and no text on plain prints (skips without
  weights); bun test for the offer logic.
- [x] t08 Docs: README, CHANGELOG, DECISIONS, BACKLOG; probe scripts in `tools/ocr_probe/`.

## Rulings (agent, 2026-12-17)

1. Model: PP-OCRv3 English det + rec (Apache-2.0, RapidOCR's ONNX export, 11.4 MB) in the core image like
   the other permissive models; not Tesseract (slower, half the recall, a new system package); not the
   PP-OCRv4 detector (no gain, slower). Turkish letters come back as ASCII look-alikes (Ş as S or `$`),
   which the parser folds; a Latin model with Turkish glyphs is a later option for place text.
2. Only month and full dates are offered; a bare four-digit number is never a hint (order numbers). Two-digit
   years read like the web date field (30–99 → 19xx). Numbers are day first; US order only when day first
   is impossible.
3. Only text that ends inside a light paper border counts (border depth from the edge, paper grey ≥ 150):
   text inside the picture and on black borders is never offered (shortcut comment in `ocr._border`).
4. Storage: one JSON column, the confident border lines plus the date hint; Dismiss deletes it (no
   tombstone: only a new cut reads again). Apply is not an API call of its own: the web saves the hint's
   date (`text` is `1974-06`, `1983-08-12`, which the web date field reads back) through the date field, so
   Undo and `date_from_album` behave as for a typed date; the hint hides while the photo has that date.
5. Place text cannot be applied as a place (a place needs coordinates): each other printed word of three
   letters or more is a button that types it into the place search.
6. Priority: no new queue; `photo_ocr` is claimed last (`jobs.LOW`), so the next page's split, renders and
   faces never wait for queued hints (one read already running still finishes first with one worker).
7. No backfill: photos cut before this version get no hint (a re-cut reads them).
8. Memory over speed: onnxruntime arena off for the two OCR sessions (~100 MB less held per worker, ~15 %
   slower).
9. Measured on synthetic prints only; real prints and a Pi go to BACKLOG Later.
10. Review shows the hint without a reload: a cut sets `photos.printed_pending` (only when the weights are
    present, so installs and tests without them queue nothing) and Review polls while it is set; the job
    clears it.
11. Parser: a month name with two digits below 30 is no hint (`DEC 25` may be a day); `MON D YY` is a date.
