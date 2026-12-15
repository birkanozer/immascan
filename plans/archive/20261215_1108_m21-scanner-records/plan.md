# m21 scanner records: implementation plan

**Goal:** one scanner per physical device with ordered ways in and automatic fallback.
**Spec:** `plans/20261215_1108_m21-scanner-records/design.md` (read it first).
**Execution (user, 2026-12-15):** implementers agy `gemini-4-neon-high` in the branch worktree (no git, no docker; main loop commits); t01 (live hardware) by a Claude Sonnet subagent; per-task reviews Claude Sonnet; final review Claude Opus. Estimate 5-7 h. Target v1.12.0.

## Global Constraints

- Serial numbers, the scanner's IP and real scans never go into git, logs or the ledger; live outputs only under /data/immascan-probe.
- Migration 0010 keeps every existing scanner's presets and every scan's link to its scanner; it is reversible on a copy of a real database.
- EN source strings with TR translations; the API returns codes.
- No Docker control from the app.

## Review Focus

1. A database with an Epson Scan 2 USB row and an eSCL row of the same device (same serial) and different presets: after 0010 one scanner, presets of the USB row, both paths, scans still linked. (t02 test)
2. Two scanners of the same model without serials stay two scanners; merge works and keeps the chosen name and presets. (t02 test)
3. USB unplugged: the scan falls back to Wi-Fi and the note says so; an empty platen on USB does not fall back. (t03 test)
4. A preset resolution the fallback path lacks snaps to the nearest one. (t03 test)
5. Removing the preferred path leaves the scanner with the rest; removing the last removes the scanner. (t02 test)

### t01 live check on the L3350 (Claude Sonnet, docker test env)
Whether Epson Scan 2's device-name serial equals eSCL pwg:SerialNumber, and whether the open-source path (epson2/libusb) exposes a usable USB serial (sysfs). Report only yes/no and the field names, never the values.

### t02 data, migration, API
scanner_paths model + migration 0010 (merge by serial); ScannerOut with paths; add attaches to a matching scanner; POST /api/scanners/{id}/merge (body: other id, keep); DELETE /api/scanners/{id}/paths/{pid}; serial read from Epson Scan 2 names and eSCL capabilities. pytest for Review Focus 1, 2, 5.

### t03 scan fallback
Ordered paths; fallback only on unreachable/missing device codes; scan records the used path and the reason; resolution snap. pytest for Review Focus 3, 4.

### t04 Settings › Scanners and the Scan page note
One card per scanner with ordered paths, "preferred" mark, Remove per path, "These are the same scanner" for same-model scanners (dialog picks name and presets); Scan page shows the path note. bun test for pure logic; EN/TR.

### t05 e2e, accessibility, docs
e2e for merge and path removal; axe at 390/1440 light/dark EN/TR on Scanners; README, CHANGELOG [Unreleased], CLAUDE.md where scanners are described.
