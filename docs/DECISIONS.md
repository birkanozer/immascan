# Decisions

One line per decision, newest last.

- [0001 — Single core container with SQLite and in-process job queue](../plans/archive/20261209_2057_initial-specs/decisions/0001-single-container-sqlite.md)
- [0002 — Deviations from the house web profile](../plans/archive/20261209_2057_initial-specs/decisions/0002-deviation-from-web-profile.md)
- [0003 — Scanning via SANE (scanimage subprocess); import as first-class input](../plans/archive/20261209_2057_initial-specs/decisions/0003-scanning-via-sane.md)
- [0004 — Permissive built-in models; optional models in runner containers](../plans/archive/20261209_2057_initial-specs/decisions/0004-pluggable-models-runner.md)
- [0005 — Local-first geocoding (GeoNames) and maps (PMTiles), online optional](../plans/archive/20261209_2057_initial-specs/decisions/0005-local-geocoding-and-maps.md)
- [0006 — Licence: PolyForm Noncommercial 1.0.0 + CLA](../plans/archive/20261209_2057_initial-specs/decisions/0006-licence-polyform-nc.md)
- [0007 — Own, classical-first image pipeline](../plans/archive/20261209_2057_initial-specs/decisions/0007-classical-restoration-pipeline.md)
- [0008 — Release builds and publishes on GitHub Actions; tests stay local](../plans/archive/20261209_2225_m08-publish/decisions/0008-release-builds-on-github-actions.md)
- PrimeReact pinned to 10.9.9 (MIT); v11 moved to the PrimeUI licence (m0 ruling).
- First-run setup is unauthenticated (LAN-only accepted risk); README tells users to set the password right after first start (m0 ruling).
- next-intl without middleware for the static export: `[locale]` segment + `generateStaticParams` + `setRequestLocale`; `/` picks saved → browser → en client-side (m0 ruling).
- Version comes from the tag via the `IMMASCAN_VERSION` build arg; manifests stay at 0.0.0 (m0 ruling).
- Brand identity: "night" palette (indigo tiles, carnelian wedge, teal scan line), Space Grotesk/Inter, voice and claims guard in [docs/brand/brand-guide.md](brand/brand-guide.md); marketing claims follow CHANGELOG only.
- [0009 — eSCL is driven directly (httpx), SANE stays for USB; scans are stored as received](../plans/archive/20261210_0112_m01-scan-probe/decisions/0009-escl-direct-client.md)
- Cleanup deletes unnamed face samples with their photo; named samples, people and export hashes stay (m05 ruling, data minimisation per 05-compliance).
- Automatic colour correction is off by default (Settings, "Correct faded photos automatically"; the Scan page overrides it per scan or import; the per-photo switch and the Advanced steps stay in Review), so originals are kept as scanned (m07 r2 ruling, supersedes the next line's default). FR-13 colour restoration, when automatic, is on only for prints that look faded (channel end points drifted apart with lifted blacks, or a yellowed paper border); unfaded, toned (sepia, B&W), low-key and high-key prints keep their look unless the user turns it on (m03 ruling).
- Duplicates need pHash ≤ 6 and dHash ≤ 10 ("possible" up to pHash 12); colour restoration is a float pipeline recomputed per render (no stored LUT yet) (m03 rulings).
- Near-duplicates also use DINOv2 ViT-S/14 with registers (onnx-community 8-bit export, Apache-2.0 via its base model): CLS of the whole render squashed to 224 px, the new photo's four quarter turns against stored upright vectors; cosine ≥ 0.85 duplicate, ≥ 0.80 possible, not the plan's 0.95/0.90 (on harsh synthetic rescans of 300 CC BY photos, ±2° skew, ±5 % crop or margin, colour, blur, JPEG 70 and a random quarter turn, those catch 2 % / 34 %; 0.85/0.80 catch 66 % / 84 % with no false pair among 89,700); hash OR embedding, the stronger level wins; vectors keyed by model id so m15 can switch models (m10 rulings).
- Online place search (Nominatim) is off by default; the public server URL is prefilled and a checkbox turns it on (ImmaScan/<version> User-Agent, ≤ 1 request/s, search on submit). Installs that already saved a URL count as enabled (m07 ruling).
- Albums (m14, planned): a built-in Default album always uses the global settings; album bulk date/place only fill empty photo fields; unconfirmed automatic face tags are not recognition samples (user request + rulings, 2026-12-10).
- Render versions (m13, planned): server-side cache keyed by source + settings, kept N days (default 5), plus an in-browser preview of the global colour steps from server-sent curves; no in-browser layer editor (user choice, 2026-12-10).
- Orientation classifier (orientation-v1, MobileNetV3-Small on CC BY 2.0 Open Images) runs after deskew, averages four turns and marks photos unsure below p 0.9; faces vote first; the weights ship as an optional release asset (m09 rulings).
- Epson Scan 2 support (m12): official files only (sha256 + size allowlist), prepared by a one-shot `immascan-drivers` container (no network, non-root, never runs package scripts) into a named volume the app mounts read-only; the network plugin only after the user accepts Epson's licence in the UI; a failed preparation is retried only when inputs change or the user asks; the drivers service starts after the app is healthy (m12 rulings).
