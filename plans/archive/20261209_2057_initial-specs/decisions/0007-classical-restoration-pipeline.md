# 0007 — Own, classical-first image pipeline

- Status: accepted (2026-12-09); see reports/20261209_2057_research-imaging/report.md
- Decision: OpenCV classical split/deskew; YuNet 4-rotation vote for orientation (no permissive orientation model exists); classical colour restoration (percentile stretch, neutral balance, gamma, LAB levels, CLAHE) via LUT from downsampled stats; dust via top-hat/median-diff mask + Telea, MI-GAN for larger defects; pHash+dHash dedupe after orientation. pyvips for page I/O, never full-res float arrays.
- Rejected: Microsoft "Bringing Old Photos Back to Life" (hallucinates detail, PyTorch, dlib NC landmarks), learned orientation classifiers with unclear weights licences, AGPL YOLO/FastSAM.
- Consequences: Orientation and dust will sometimes be wrong; one-click fixes and before/after compare are core UI.
