# 0006 — Licence: PolyForm Noncommercial 1.0.0 + CLA

- Status: accepted (2026-12-09)
- Context: Author wants source-available, non-commercial use only, with the option to relicense later.
- Decision: PolyForm Noncommercial 1.0.0. Outside contributions require a CLA granting relicensing rights (CONTRIBUTING.md). Not OSI "open source"; README says "source-available".
- Consequences: Licence is GPL-incompatible: GPL tools (exiftool, scanimage) are used only as separate programs via subprocess; no GPL code copied (ScanSplitter, autocrop etc. are reference only). Every shipped dependency/model must be permissive or LGPL dynamically linked (libvips).
