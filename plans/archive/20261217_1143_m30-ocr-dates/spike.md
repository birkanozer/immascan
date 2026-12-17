# m30 spike — reading printed border dates on CPU

Question: can a permissively licensed OCR model, on CPU via onnxruntime, read a lab's date from a print's
white border well enough to offer it as a hint: wrong hints rare (< 2 %), time per photo inside NFR-3?
Answer: yes, with PP-OCRv3 English (detection + recognition), for month and full dates; not for a bare year.

## Candidates

| | Licence (weights) | Size | Fit |
|---|---|---|---|
| PP-OCRv3 en det + rec (PaddleOCR), RapidOCR's ONNX export, HF `SWHL/RapidOCR` @ 1cfba2e9 | Apache-2.0: PaddleOCR's own model cards on HF (`PaddlePaddle/PP-OCRv3_mobile_det`, `PaddlePaddle/en_PP-OCRv3_mobile_rec`) declare `license: apache-2.0`; the conversion repo's card too; PaddleOCR LICENSE pinned at commit 5cf92330 | 2.4 MB + 9.0 MB | onnxruntime only (already a dependency); character list in the ONNX metadata |
| PP-OCRv4 (ch) det, same rec | Apache-2.0 | 4.7 MB | no better (179 vs 181 right on the 400 set), 391 vs 265 ms |
| Tesseract 5 (`eng`, psm 11) | Apache-2.0 (code and tessdata) | system package | 51 % found, 8.9 % wrong hints, 1.4 s per print: a worse fit, and a new apt package plus a subprocess |
| docTR / OnnxTR | Apache-2.0 | 16 MB+ det | not tried: PP-OCR met the bar first at a third of the size |

## Synthetic set (`tools/ocr_probe/gen.py`, nothing generated is in git)

A photo (the CC BY Open Images thumbnails the orientation spike fetched, upscaled to 1500–2000 px; no real
personal photos) aged with `tools/orientation/augment.degrade` (its own extra border left out), on a paper
border (3.5–9 % of the short side, the foot up to 1.8x, 12 % borderless), then in the border, by draw:
62 % a date (EN month names, Turkish ones with Ş/Ğ/İ, `JUN 74`, `OCT • 1979`, `12.08.1983`, `12/08/83`,
`MAY 1968`, `APR 19 1990`, `1979`; 15 % with a place line), 20 % other text (brands, lab names, places, roll
codes like `12 83`, order numbers `No. 1975` and bare `1962`/`1987`), the rest nothing; 20 % get a sharp
sign inside the picture near an edge (`EST. 1987`, `SALE 12.08`, `12.08.1983`, `MAY 1968`, `1962`, white or
dark board); 9 fonts incl. a procedural dot-matrix; ink black, brown, blue, purple, grey at 45–100 %; blur,
grain, JPEG; any quarter turn (OCR runs on the master, before orientation).

## Pipeline (as shipped, `apps/api/src/immascan_api/ocr.py`)

Master to 1600 px long side (pyvips thumbnail, no full-size float array) → four outer bands of 15 % of the
short side, each turned outer edge up → DB text boxes → boxes at one height joined into a line, read both
ways up (CTC), the likelier way kept → a line counts only at mean character confidence ≥ 0.85 and when it
ends inside the paper border (rows from the edge that are mostly the light paper colour) → parse (day
first; look-alike letters in numbers; Turkish months) → one hint per print: a four-digit-year reading
overrules a two-digit one it contradicts, readings that still contradict give none.

## Numbers

Development: a 40-print dev set, then a 400-print set that the parser and the 0.85 cut were tuned on
(181/219 right, 0 wrong at 0.85). Advisor review: not held out, negatives too easy → frozen, harder
negatives and Turkish glyphs added, fresh sets.

- set_final (1000, seed 7), first paper check (flat strip to the edge): 444 right (82.2 % of 540 dated),
  25 wrong (5.3 %). Inspection: the generator's inner signs often sat on augment's own second border (a
  label artefact), plus 8 bare border numbers. Paper check replaced by the border-depth check; generator
  fixed.
- **set_final3 (1000, seed 21, held out, frozen pipeline; 546 dated, 454 undated, 200 with in-picture
  text, 11 bare border numbers):** 441 right (80.8 %), 14 wrong (3.08 % of hints): 10 bare border numbers
  read as years, 4 in-picture signs (three `12.08.1983`, one `MAY 1968`); no misread date.
- Bare years dropped after that run (a lone four-digit number may be an order number), the same reads
  scored again: **389 right (71.2 % of dated), 5 wrong (1.27 % of hints; 95 % Wilson upper bound
  2.9 %)**: four in-picture signs and one sign that a bare year on the border used to contradict; the 52
  right bare-year hints are lost.
- After the advisor's second review (the bare-year rule was chosen on set_final3, so its 1.3 % is not held
  out) and two parser fixes (`JAN 12 74` is a full date, `DEC 25` no hint): **set_final4 (1000, seed 33,
  generated after the code was frozen, `tools/ocr_probe/measure.py` unchanged; 528 dated): 401 right
  (75.9 % of dated), 4 wrong (0.99 % of hints; 95 % Wilson upper bound 2.5 %)**, all four date-shaped signs
  inside the picture near the edge (three `MAY 1968`, one `12.08.1983`); 494 ms per print mean, 441 median,
  780 p95; peak RSS 395 MB (the process, API modules included). This is the number the decision rests on.
- After the final review (border check before detection, so paperless bands are skipped; recognition in
  batches of 16; `DEC 30`/`DEC 31` no hint): **set_final5 (1000, seed 45, fresh; 567 dated): 421 right
  (74.3 %), 6 wrong (1.41 % of hints; Wilson upper bound 3.0 %)**: four in-picture signs, one in-picture
  sign beside a bare border year, one misread (`01.11.73` read `1.11.77`); 359 ms per print mean, 336
  median, 572 p95; peak RSS 364 MB.
- Speed (set_final3), x86 desktop, 2 onnxruntime threads (Pi-like), memory arena off, master decode included:
  375 ms per print mean, 336 median, 587 p95. Arena on: ~15 % faster, ~100 MB more held by the worker.
- Memory: the process (API modules imported, 172 MB) peaks at ~300 MB after 40 prints and 459 MB after
  1000 (decode of the largest PNGs included).
- Pi: not measured (no hardware here). A Pi 5 is roughly 2–3x slower per core: ~1 s per photo, as a
  job that runs after every other queued job.

Real prints were not tried (none may enter the repo, and none were at hand): the 1 % is on synthetic
prints only, and every wrong hint left is a date-shaped sign in the picture near the edge that the border
check took for border (the in-picture text was made sharp and frequent on purpose). Reproduce: `uv run python tools/ocr_probe/gen.py PHOTOS OUT 1000 21`, then
`IMMASCAN_WEIGHTS_DIR=~/.cache/immascan/models uv run python tools/ocr_probe/measure.py OUT`.

## Decision

Ship: wrong hints 1.0 % on the held-out set_final4 (< 2 %) for month and full dates, ~0.5 s per photo on x86 as a low-priority job
(NFR-3's 4-print page in ~5 s is about the cut and render; OCR is claimed after every other queued job,
but with one worker a read already running still holds up a split or scan started meanwhile, by up to one
photo's read, ~0.5 s on x86, an estimated 1-2 s on a Pi).
