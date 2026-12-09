# 0008 — Release builds on GitHub Actions; tests stay local

- Status: accepted (2026-12-10)
- Decision: a `v*` tag push (or a manual run with a tag) makes GitHub Actions build the core and model-runner images natively per arch (`ubuntu-24.04`, `ubuntu-24.04-arm`), push them by digest to GHCR and merge them into one manifest (`vX.Y.Z`, `X.Y`, `dev`). A push to `main` retags the release on that commit as `latest`. Actions only builds and publishes; the gate (lint, types, tests) runs locally before a release is tagged.
- Why: native arm64 runners are free for public repos, so no qemu builds; keeping tests local avoids a second source of truth for the gate and keeps CI minutes and permissions small (`contents: read`, `packages: write`, third-party actions pinned by commit SHA).
- Rejected: building on the maintainer's machine under qemu (slow, arm64 unverified); running the full gate in Actions (duplicates the local gate; Playwright and export integration tests stay outside it anyway).
- Consequences: nothing in CI stops a bad tag, so the maintainer runs the gate before tagging. `latest` follows promotion to `main`, not the tag.
