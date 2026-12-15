# m21 scanner records: design

Approved by the user on 2026-12-15. "User" marks the user's decisions; everything else is the main loop's call.

## Intent

One physical scanner reached several ways (USB through Epson Scan 2, USB through an open-source SANE backend, Wi-Fi through eSCL) shows today as several scanners, and a scan uses exactly the entry the user picked. The user wants one scanner per device, and scans that take the best way in.

## Decisions

- (user) All entries of one device sit under one scanner. Scans prefer the vendor driver over an open-source backend, and USB over Wi-Fi; the other ways are fallbacks.
- (user) Entries are merged automatically only when the serial number proves they are one device. Anything else stays separate, and Settings offers "These are the same scanner" for two scanners with the same model name.
- Data: the `scanners` row stays the physical scanner (name, presets). A new `scanner_paths` table holds its ways in: kind (`sane` | `escl_manual`), sane_device or url, tls_verify, capabilities, serial (nullable). Migration 0010 moves each scanner's way into one path, then merges scanners whose paths share a serial (the merged scanner keeps the presets of the scanner whose path ranks first). Serials are never logged.
- Order: vendor driver first (Epson Scan 2 USB, then Epson Scan 2 network), then open-source SANE USB, then eSCL. Fixed by kind, not user-editable.
- Fallback: a scan tries the paths in order; a path counts as failed only when the device cannot be reached or is missing (not for a scan error like an empty platen). The scan records which path it used and why it moved on, and the Scan page shows that note. A preset value a path lacks (e.g. a resolution) snaps to the nearest value it offers.
- Adding: a detected SANE device or an eSCL address whose serial matches a scanner becomes a path of that scanner, not a new scanner. "These are the same scanner" merges two scanners (the user picks which name and presets stay); "Remove" takes one path off a scanner (the last path removes the scanner, as today).
- Settings › Scanners shows one card per scanner with its paths in order, the first marked preferred.

## Non-goals

No change to scan options, presets or the Scan page beyond the path note; no user-editable order.
