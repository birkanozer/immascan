# m07-release-1-0 — plan

Outcome: v1.0.0 — the whole flow (scan/import → split → review → restore → metadata → faces
→ ready → export → cleanup) works end to end in the UI, the image runs on amd64 and arm64,
and the docs let a stranger install and use it. Estimate: ~3 h (4 tasks). Actual: (filled at
release).

Inputs: all specs (`plans/archive/20261209_2057_initial-specs/`), BACKLOG Fixes, the
milestone reviews' deferred items, `docs/DECISIONS.md`.

## Rulings
- Flow gap found in m03's e2e: there is no way to mark a photo ready. Add `ready` to the photo
  PATCH (status review ↔ ready; ready needs a cut master, never blocks on missing date/place),
  a "Ready ✓" button + keyboard shortcut in Review, a "ready" filter, and batch "mark ready".
- Screenshots for README/docs come only from synthetic pages (generator from m02 tests) with
  public-domain faces (SOURCES.md), never from real scans.
- E2E (Playwright) runs outside the gate (`apps/web/e2e/`), documented command.
- arm64 image is built and smoke-tested under qemu here (binfmt installed).

## Tasks
- t01 ready flow: verify (implemented in m03 r2); batch mark ready in the Review list if missing.
  exported), batch mark ready; Export screen picks ready photos by default (already) — verify.
- t02 fixes and polish: BACKLOG Fixes (SFTP test thread warning), dark mode (deferred in m0)
  using the brand tokens, empty states, job errors shown with translated codes, a11y pass
  (axe via Playwright on each screen).
- t03 e2e + images: Playwright e2e of the whole flow on a synthetic page (folder export, then
  exiftool read-back), multi-arch image build (amd64 + arm64 under qemu) with weights stage,
  container smoke test (health, import, split, export) on both arches.
- t04 docs: README (what it is, screenshots, quick start, platform matrix, model notes, privacy/
  KVKK-GDPR note, licence, contributing), deploy/README check against the real install flow,
  docs/ user guide (scan tips: dark sheet, 600 dpi; workflow), CHANGELOG 1.0.0, BACKLOG triage.
