# m23-compare-ab — plan

- t01 API: `POST /api/photos/{id}/colour/preview` (preview-size JPEG for any colour settings incl. CLAHE; validation as ColourIn; tests).
- t02 web logic: compare sources (original / pinned A / before last change) and the differing-settings list as pure `lib/` code with bun tests (extends `lib/looks.ts`).
- t03 web UI: compare bar (source picker, Pin, Alternate, labels with +N popover), Alternate crossfade, diff map on any pair, server preview for looks with local contrast.
- t04 web UI: unified Instagram-like Review layout (pinned photo on phone, preset thumbnail strip with tap/hold, edit tool row), desktop same components.
- t05 verification on the dev server (Playwright 390/1440, EN/TR, light/dark, axe), screenshots; e2e screens spec updated.
Execution: subagent-driven, per-task Sonnet review, final Opus review, gate, release, promote to main (user 2026-12-17: may promote).

## Binding notes (advisor, 2026-12-17)
- t01 resolves a null keep_tone through `restore.with_tone`, as `/colour/lut` does; CLAHE depends on resolution, so the endpoint's output is tested against the real render downscaled to preview size (preview must match what export gives).
- Pinned A is also cleared on a crop or rotation change, not only on a photo switch.
- t03 (m23) and t04 (m24) run one after the other: both rewrite `compare.tsx` and `review/page.tsx`.
- t04 first reproduces the photo scrolling away at 390 px with Advanced open (m16 claims a sticky photo); "photo still in the viewport with the panel scrolled to the bottom" becomes a Playwright assertion.
- Worktrees: each brief creates its worktree from the feature branch explicitly (`git worktree add -b <branch> <path> feature/...`); the Agent isolation worktree started from dev last time.
- Promote rule for the night run: promote a release to main only on gate exit 0 and a final-review SHIP; otherwise leave it on dev, record why, and go on with the next milestone.
