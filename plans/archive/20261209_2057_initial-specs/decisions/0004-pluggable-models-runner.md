# 0004 — Permissive built-in models; optional models in runner containers

- Status: accepted (2026-12-09)
- Context: InsightFace weights (buffalo_l, antelopev2) are non-commercial research only; redistributing them in our image is not allowed. YuNet (MIT) and SFace (Apache-2.0), MI-GAN (MIT) are redistributable.
- Decision: Built-ins ship in the core image and run in-process (onnxruntime CPU). Optional models run in one generic `immascan-model` image, one container per model selected by `IMMASCAN_MODEL`; weights download on first start into the runner's volume after licence acceptance, verified by sha256. Core only stores runner URLs; it never controls Docker (no socket mount).
- Consequences: Each embedding stores model_id; each face sample keeps a 112 px crop so a model switch re-embeds without losing names. Extra runners cost RAM; documented for Pi.
