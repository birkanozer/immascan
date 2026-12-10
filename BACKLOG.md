# Backlog

## Incoming
<!-- The user adds anything here, in any form. Claude empties it at every triage. -->

## Milestones
<!-- Living roadmap (seeded from plans/archive/20261209_2057_initial-specs/10-roadmap.md). Order = priority. -->
### m02-split-crop — split a multi-photo page into straight, oriented photos · status: planned · est. 4-5 h
- [ ] t01 pyvips ingest + preview, synthetic test-page generator
- [ ] t02 print detection (OpenCV) + deskew + master crops
- [ ] t03 orientation vote (YuNet) + rotate actions
- [ ] t04 crop editor UI + before/after component
### m03-restore — colour restoration, dust removal, duplicate warning · status: planned · est. 4-5 h
- [ ] t01 non-destructive settings + re-render pipeline
- [ ] t02 colour restoration (classical) with golden tests
- [ ] t03 dust mask + Telea + MI-GAN, mask editor
- [ ] t04 duplicate check (pHash/dHash, export hashes)
### m04-metadata — dates, places, maps, descriptions written to EXIF/XMP · status: planned · est. ~4 h
- [ ] t01 fuzzy dates + description + batch edit
- [ ] t02 GeoNames packs + FTS geocoder, Nominatim provider, favourites
- [ ] t03 map picker (online tiles + PMTiles region download)
- [ ] t04 exiftool writer + round-trip tests
### m05-faces — name people across photos with life stages · status: planned · est. 4-5 h
- [ ] t01 detection + sample crops + embeddings (model_id)
- [ ] t02 people, stages, suggestions API + UI
- [ ] t03 model runner image + registry (InsightFace user download) + embedder switch/re-embed
### m06-export — send photos to folder/SMB/FTP/SFTP/Immich and clean up · status: planned · est. ~3 h
- [ ] t01 targets + encrypted secrets + export jobs (folder, SFTP, FTP/FTPS)
- [ ] t02 SMB + Immich (+ face-import hint)
- [ ] t03 cleanup policies (auto / manual / after N days)
### m07-release-1-0 — v1.0.0 ready for others · status: planned · est. ~2 h
- [ ] t01 final platform matrix, screenshots from synthetic data, docs
- [ ] t02 hardening review + e2e; decision on going public + GHCR

### m09-orientation-model — orientation classifier trained on CC-BY data (replaces the face vote as primary signal) · status: planned
- [ ] t01 dataset (CC-BY images, licence list), training script, small ONNX model
- [ ] t02 integrate with the face vote; accuracy report
### m10-near-duplicates — embedding-based near-duplicate detection (DINOv2 / SigLIP2) · status: planned
- [ ] t01 embedding model (licence check), cosine search, thresholds on real rescans
### m11-worker-container — separate worker container for faces and image processing · status: planned
- [ ] t01 worker entrypoint + compose service; API keeps the queue; Pi memory notes

## Fixes
<!-- bugs and small changes that are not worth a milestone; each ships as a fix -->
- [ ] Leak guard in the gate for the public repo (gitleaks + personal string lists, oafe `tools/leak_scan.py` pattern) (patch)

## Later
- Read printed date/place text on photo borders (OCR) to pre-fill metadata.
- mDNS discovery of network scanners (host network on Linux); manual URL only for now.
- USB scanning for the Epson L3350: retest with epsonscan2 6.7.93+ (6.7.80 lacks the device).
- Dark mode (deferred in m0).
- Progress reporting from job handlers (the dispatcher only sets progress 0 to 1 on completion).
- Multi-user support.
- Google Photos export (append-only scope; OAuth verification hassle for self-hosters).
- iCloud export (experimental, unofficial pyicloud upload).
- Other scanner brands: test matrix and brand notes.
- Reverse-proxy / internet exposure example with TLS (then revisit unauthenticated first-run setup).

## Debate
