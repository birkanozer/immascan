# m23-compare-ab — plan

- t01 API: `POST /api/photos/{id}/colour/preview` (preview-size JPEG for any colour settings incl. CLAHE; validation as ColourIn; tests).
- t02 web logic: compare sources (original / pinned A / before last change) and the differing-settings list as pure `lib/` code with bun tests (extends `lib/looks.ts`).
- t03 web UI: compare bar (source picker, Pin, Alternate, labels with +N popover), Alternate crossfade, diff map on any pair, server preview for looks with local contrast.
- t04 web UI: unified Instagram-like Review layout (pinned photo on phone, preset thumbnail strip with tap/hold, edit tool row), desktop same components.
- t05 verification on the dev server (Playwright 390/1440, EN/TR, light/dark, axe), screenshots; e2e screens spec updated.
Execution: subagent-driven, per-task Sonnet review, final Opus review, gate, release, promote to main (user 2026-12-17: may promote).
