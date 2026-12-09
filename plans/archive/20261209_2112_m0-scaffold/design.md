# m0-scaffold — design

The design of record is the approved initial specs (`plans/20261209_2057_initial-specs/`):
02-architecture (single container, FastAPI serving a static Next.js export, SQLite, in-process
job dispatcher), 04-security (password, session, CSRF, secret.key), 08-testing (gate, fixture
guard), 09-deployment (images, compose, hardening), ADR 0001/0002.

m0 delivers only the skeleton those specs describe: workspace, tooling, health, DB + migrations
for `settings` and `jobs`, the job dispatcher, auth, the localized web shell, the container
images and compose example. No scanning, image processing, faces or export code.
