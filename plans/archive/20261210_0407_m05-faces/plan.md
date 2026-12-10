# m05-faces — plan

Outcome: faces on photos are found, the user names people and their life stage, ImmaScan
suggests names on other photos, and names are written into exported files.
Estimate: ~5 h (3–4 tasks). Actual: (filled at release).

Inputs: specs (01 FR-30..35, FR-40..42; 03 people, face_samples, face_embeddings, photo_faces,
models; 06 Faces/People/Models endpoints + model runner protocol; 07 Review faces + People
screen + Settings Models; 05 compliance), ADR 0004, research platform report §2 (YuNet MIT,
SFace Apache-2.0, InsightFace non-commercial: runner download only). Built on m02 (photos,
rotation, YuNet already in the image) and m04 (metadata writer: MWG regions + PersonInImage).

## Rulings
- Built-in pipeline: YuNet detection on the oriented render, 5-point alignment to 112 px,
  SFace embedding (ONNX, sha256-pinned, SOURCES.md with licence); every embedding row stores
  model_id; every sample keeps its 112 px crop (PNG) under <data>/faces/.
- Suggestions: brute-force cosine over all samples of the active model (NumPy), best per person,
  threshold from SFace's published cosine threshold (~0.363) with "likely"/"maybe" bands.
- One name on many different faces is normal; samples carry stage (childhood/youth/adulthood/
  unknown), suggested from birth year + photo date (thresholds in settings).
- Model runner image: generic FastAPI app, `IMMASCAN_MODEL` selects a registry entry (weights
  URL + sha256 + licence + I/O); downloads into /models only after `IMMASCAN_ACCEPT_LICENCE=true`;
  core stores runner URLs only. Switching the active embedder enqueues a re-embed job over all
  stored crops; names are never lost.
- Export: m04 writer receives the confirmed faces (MWG regions on the oriented image) and names;
  the per-target `strip_faces` option (m06) becomes active here.
- Privacy: "delete all face data" and per-person delete (05-compliance).

## Tasks
- t01 detect + samples + embeddings: face detection job after orientation, photo_faces + samples,
  SFace embeddings, manual box add/move/delete; tests on public-domain faces (SOURCES.md) or
  synthetic where possible, `@pytest.mark.models` skip when weights absent.
- t02 people + suggestions: people CRUD, assign/confirm/reject, stage suggestion, suggestions API;
  Review face boxes + naming UI; People screen (stages, move/delete samples).
- t03 runner + models: model-runner registry (InsightFace buffalo_l entry, licence gate),
  runner /detect /embed endpoints, core Models settings, embedder switch + re-embed job.
- t04 export wiring: faces into the writer (MWG + PersonInImage + People keywords), strip_faces
  enabled, delete-all-face-data; e2e test import → split → faces → name → export folder →
  exiftool read-back.
