# Open questions

1. **L3350 scan path (m1).**
   - Does it expose eSCL (`/eSCL/ScannerCapabilities`)? Which max dpi and formats?
   - WSD only? Does a free SANE backend (epson2/epsonds) see it over USB?
   - Does epsonscan2 list it?
   - The outcome decides the documented path for this device.
2. **next-intl in static export.** Confirm App Router + `output: 'export'` +
   `setRequestLocale` without middleware works with the current version (m0); fallback is
   a client-side locale provider.
3. **Model runner registry.** Exact InsightFace weights source (Hugging Face mirror used
   by Immich?), sha256 values, and alignment details (5-point landmarks from YuNet vs the
   runner's own detector).
4. **PMTiles country sizes.** Real sizes for country extracts (`pmtiles extract --dry-run`)
   to show estimates in the UI; maximum zoom for offline regions (default 14?).
5. **Pi 5 performance.** Measure split/orient/colour/MI-GAN times in m2–m3, then adjust
   NFR-3 targets and defaults (e.g. preview dpi, MI-GAN tile size).
6. **Going public.** When to flip the repo public and publish to GHCR (decision at m7).
7. **Stage thresholds.** Defaults <13 / 13–25 / >25 are a guess; adjust after use.
