# m27-ops-polish — jobs, lists, theme, e2e, proxy

Branch `feature/m27-ops-polish` from dev at v1.21.0. Unattended milestone: the agent makes the rulings below
and records them; the user reviews at milestone exit.

## Tasks

- [x] t01 Jobs: `status` filter on `GET /api/jobs` (kind and cursor exist); Jobs screen gets status/kind
  filters and "Load more" on the cursor (own infinite query; header and Scan keep `useJobList`).
- [x] t02 Review (and Gallery) beyond 200 photos: the list query follows `next_cursor` to the end.
- [x] t03 Progress from the handlers with real loops: export (per photo), cleanup (per chunk),
  masters_retile (per photo), re_embed (per sample); `JobLine` and the Jobs screen show it.
- [x] t04 Settings help as tooltips: house `Help` component ((i) button, hover/tap/focus, Escape, 44 px,
  `role="tooltip"` element kept in the DOM under the help id, inputs keep `aria-describedby`); the hint lines
  on the settings pages go; e2e check updated.
- [x] t05 Manual theme switch (system/light/dark) in Settings > General, stored in localStorage, applied
  before paint; logos follow it.
- [x] t06 e2e: a Turkish pass of the main flow with a failed export first (folder target blocked by a file:
  error shown, 0 done, photos stay ready, no file) and then a good export; theme e2e.
- [x] t07 Reverse-proxy example with TLS (Caddy): `deploy/Caddyfile` + `deploy/compose.caddy.yaml`, README.

## Rulings (agent, 2026-12-17)

1. Tooltips: a house `Help` component, not PrimeReact's Tooltip (no `aria-describedby`, no tap handling, text
   mounted only while shown). Converted: per-setting help on the four settings pages and the Add scanner dialog;
   kept as text: section intros, warnings, merge-dialog prose, People birth-date note, job-line notes.
2. Theme switch lives in Settings > General (the header is full at 390 px); `system` is the default. The switch
   rewrites the media text of same-origin `prefers-color-scheme` rules (CSSOM), so the PrimeReact dark theme needs
   no second copy; a body script applies it before first paint; the logo is two images.
3. Jobs status filter has no "cancelled" (stored as failed + `cancelled`); the Jobs screen has its own infinite
   query, the header/Scan keep the newest 50.
4. Review and Gallery load every page into one list (500 a request) instead of an infinite query: ten optimistic
   edits, the counter and the deep link expect one list.
5. Progress only where a real loop commits per item (export, cleanup, retile, re-embed); split/crop not (the cut
   holds the write lock), single-step kinds stay indeterminate. Export job error becomes `export_failed`.
6. e2e: one Turkish test after the English flow covers the TR pass and the failed export (folder path that is a
   file → `folder_not_writable`), then exports to the good target so Review is empty for screens.spec.
7. Proxy: Caddy (shortest), used as `compose.override.yaml` (the updater keeps that file), app port reset,
   internal `edge` network shared only with Caddy, forwarded headers trusted from Caddy's fixed address only
   (security review: not the subnet, which includes the gateway), `tls internal` for LAN names.
