# m33 loose ends 2 — plan

User request (2026-12-18): Pi 5 measurements either dropped or tried synthetically in Docker containers;
OCR date hints added to the debug log; "other scanner brands" dropped from the backlog; the remaining small
items solved; ship to main and update lab-immascan.

## Tasks

- **t01 OCR hints in the debug log** (opus/high). While Settings > Debug is on, every printed-date OCR run
  writes one row: found text, parsed date and precision, confidence, border side, time per photo, model id,
  app version, and the outcome (pending, applied, dismissed, applied-then-changed, deleted, no-text,
  failed). No pixels, file names or paths, same as the orientation rows. Rows join the existing CSV/JSON
  download and the clear button (one log per kind, or a `kind` column: implementer's call, minimal).
- **t02 Duplicates compare, different aspect ratios** (sonnet/high). The Review compare view shows two
  duplicate photos with different aspect ratios side by side without distortion or a misleading overlay.
- **t03 mDNS discovery edge cases** (sonnet/high). A PTR-only answer triggers a follow-up SRV/TXT query so
  the scanner is listed; on a multi-homed host the query goes out on every non-loopback IPv4 interface.
- **t04 Synthetic Pi 5 measurement** (sonnet/high, runs alone, memory-bound). The arm64 core image and the
  arm64 model-runner image are built (buildx + qemu) and smoke-tested (`scripts/smoke.py`); timing and
  memory are measured in an amd64 container capped like a Pi 5 (`--cpus=4 --memory=8g`, 4 GB variant too)
  for split/orient/render, orientation v1/v2 and OCR. qemu timings are not used as speed numbers. A
  script under `scripts/` makes it repeatable; results go to reports/ (written by the main loop).
- **t05 Backlog** (main loop). "Other scanner brands" removed; Pi 5 items replaced by the synthetic
  results with the caveat; shipped items removed.

## Rulings

- Pi numbers: capped amd64 containers give a rough upper-bound proxy for memory and an order-of-magnitude
  for time; a real Pi stays unverified. The first-start benchmark already falls back to v1 when v2 is slow,
  so a slow Pi is safe by design.
