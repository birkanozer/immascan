# 0002 — Deviations from the house web profile

- Status: accepted (2026-12-09)
- SQLite (WAL) instead of PostgreSQL; temp-dir SQLite per test instead of a `_test` Postgres DB.
- Next.js `output: 'export'` served by FastAPI instead of a Next.js server; next-intl without middleware.
- No Dokploy/Traefik, no compose.prod.yaml: LAN-only, published port; compose.yaml is a user-facing example.
- Images published to GHCR (multi-arch) instead of server-side builds.
- Reason: self-hosted public app for Pi/Mac/Linux users, not a service on the author's server.
