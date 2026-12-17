# Night run, 2026-12-16 22:52 → 2026-12-17 08:10 (local)

Unattended run of the BACKLOG night-run queue. Gemini (agy, gemini-4-neon-high) worked until 05:00, Claude sub-agents after the weekly reset. Every release: full gate exit 0, final review SHIP (after fix rounds where needed), leak_scan + gitleaks clean on the outgoing range, pushed to `dev` with tag, GitHub release, fast-forwarded to `main`.

## Shipped (all on `main`)

| Version | Milestone | What the user gets |
|---|---|---|
| v1.15.1 | fix batch | Photo delete cancels the photo's queued jobs instead of refusing; cleanup also clears the scan of an exported photo whose master file is gone; two racy tests made deterministic. |
| v1.16.0 | m23 A/B compare | Compare any two looks: left side Original / Pinned A / Before last change, right side Now; Pin this look; Alternate crossfade every 2.5 s (hard cut with reduced motion); one-line labels with a `+N` chip listing only the differing settings; Show what changed on any pair; instant server preview for looks with local contrast (`POST /api/photos/{id}/colour/preview`). |
| v1.17.0 | m26 export | Export targets declared in compose (`IMMASCAN_TARGET_<ID>` + `_SECRET_FILE` / `_KEY_FILE`); SFTP key login (OpenSSH, PEM, PKCS#8; encrypted at rest, write-only); target edit form; `export_root_missing` hint; lossless TIFF of the restored photo with metadata, metadata on master exports. |
| v1.18.0 | m28 loose ends | Model-runner re-key race fixed; runner image 476 → 378 MB (amd64 measured); nearest place prefers towns (GeoNames class P, migration 0013); scanner repair names the missing SANE way; mDNS discovery of network scanners (standard library; found the Epson L3350 on the LAN from the host); duplicates match quarter/half/three-quarter turned rescans; offline map labels with browser fonts. |
| v1.19.0 | m24 Review layout | On phones the photo and compare bar stay pinned at the top while only the panel scrolls (unpins while typing in a text field); icon tool row; preset strip (tap applies, 0.3 s hold previews without saving); three carried m23 fixes. |

## Not done (still in BACKLOG, in order)

- **fix batch 2**: look pairing when keep_tone resolves late (now also feeds Before last change and `+N`); e2e `scanners.spec.ts` "two scanners merge" flake (Remove stays disabled; failed in every full run tonight, unrelated to the changes); cancelled queued jobs show as failed rows in Jobs.
- **m25** restore presets and Pi speed (now also: blend strength in the browser instead of a full-master decode per local-contrast preview; preset thumbnails; the Review tool-row question below).
- **m27** ops polish (tooltips-only settings help, Jobs paging, Review past 200 photos, dark-mode switch, Turkish and failed-export e2e, TLS proxy example).
- **m29** phone shots, **m30** OCR dates, **m15** orientation v2.

Why: m23 took ~3 h of Gemini review rounds; after 05:00 the parallel work was slowed by memory. Claude Code stopped three gate runs and one e2e run because the machine ran low on memory (only ~7 GB free even when idle; something outside this run holds ~13 GB shared memory). From then on gates ran one at a time; the last two milestones ran through one combined gate and e2e at your request.

## Needs your decision

1. **Review tool row (m24)**: the design's Tone / Local contrast / Strength / Advanced row was replaced by the existing tabs with icons (Colour, Dust, Details, Faces, Crop/Rotate). Kept for now; BACKLOG m25 holds the question.
2. **Memory**: the gate does not fit next to builds or e2e. Freeing memory (or stopping other containers) lets the next night run in parallel again.

## Rulings made (also in docs/DECISIONS.md where they bind)

- Compare right side shows the saved render; the server preview is used only while unsaved, not yet rendered, or with the diff map on.
- Settings without effect (clip limit with local contrast off, balance with tone kept) are not counted as differences.
- Compose-declared target secrets come only from files, stay bound to the declared server, a bad declaration is skipped and logged by ID and error type only; a new SFTP key replaces a stored password; re-pinning a declared host key is done with `host_key` in the declaration.
- Lossless TIFF is built from the master and the settings (8-bit), never from the stored JPEG.
- No python-zeroconf (LGPL); discovered scanners are suggestions that go through the normal add path; mDNS packets with more than 64 records are dropped.
- Offline map labels use browser fonts; no glyph or sprite files are shipped.
- The m23 UI check used the Playwright e2e at 390/1440 px EN/TR light/dark on the e2e server instead of a separate dev-server pass.
- m28 and m24 were released from one combined gate and e2e run (your request); the released `dev` tree is byte-identical to the gated tree.

## Not checked

Real phones (pinned photo with the on-screen keyboard, iOS Safari), real SMB/FTPS/Immich/SFTP servers, the arm64 runner image build, mDNS discovery inside the container, offline labels on a downloaded map region, TIFF size and time on a Pi.

## Untouched in the main checkout

Uncommitted edits to `CLAUDE.md` (gate steps split with ` ::: `, a `quick` key and a test-running note) and `pyproject.toml` appeared during the run and are not from it; they are left as they are.
