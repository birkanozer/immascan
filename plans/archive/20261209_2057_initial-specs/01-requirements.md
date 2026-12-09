# 01 — Requirements

IDs are stable; new ones are appended.

## Functional

### Input
- **FR-1** List SANE devices visible to the container, and let the user add a manual eSCL
  device URL (needed where mDNS cannot reach the container, e.g. Docker Desktop).
- **FR-2** Scan with resolution 300 / 600 / 1200 dpi (only those the device reports),
  colour mode and source. The default is 600 dpi, lossless format where the device
  offers one. ImmaScan warns when only lossy JPEG or a low maximum dpi is available.
- **FR-3** Import scan files: JPEG, PNG, TIFF (8/16-bit), multi-file drag and drop. Imports
  enter the same pipeline as scans.
- **FR-4** Keep the raw scan unchanged until its photos are exported and cleanup runs.

### Processing (ImmaScan's own algorithms, whatever the source)
- **FR-10** Detect each print on a page and propose a rotated rectangle per print. The user
  can move corners, add or delete a print, and re-run detection.
- **FR-11** Deskew from the detected rectangle, then refine.
- **FR-12** Orientation (0/90/180/270): automatic from a face-detection vote. Photos with
  no faces are marked "unsure". There are one-click rotate buttons.
- **FR-13** Colour restoration (on by default, adjustable strength, can be disabled per
  photo). It is classical: percentile stretch, neutral balance, per-channel gamma, LAB
  levels, optional CLAHE.
- **FR-14** Dust/scratch removal (opt-in per photo): show the detected mask, let the user
  approve or edit it, then inpaint. Classical inpainting by default; MI-GAN for larger
  defects.
- **FR-15** Before/after compare in every processing view: draggable split slider, and a
  key or press-and-hold to show the original.
- **FR-16** Every processing step is non-destructive: settings are stored and the output
  re-rendered from the master crop.
- **FR-17** Duplicate check after orientation: perceptual hashes against photos still in
  ImmaScan and against the persisted hash list of exported photos. Hamming ≤6 =
  "duplicate", 7–12 = "possible duplicate". Warn only, never delete.

### Metadata
- **FR-20** Date can be exact (Y-M-D), year+month, year, season+year, decade, a range
  (from–to), or empty. An empty date shows a dismissible reminder and never blocks
  export.
- **FR-21** Place: type a name and get geocoder candidates with coordinates; pick from
  favourites; pick or adjust on a map. Any of these can be saved as a favourite (name +
  coordinates).
- **FR-22** Geocoder providers:
  - Local GeoNames (user downloads country packs or a cities file in settings).
  - Optional Nominatim URL (public or self-hosted), respecting its 1 req/s policy, a
    User-Agent and caching.
- **FR-23** Map:
  - Online OSM-style tiles by default (interactive use only, attribution shown).
  - Optional downloaded PMTiles regions (country or bbox) for offline use.
- **FR-24** Description/caption, free text.
- **FR-25** Batch edit: apply date / place / description to several selected photos at once.
- **FR-26** Write metadata into the exported file:
  - EXIF DateTimeOriginal (exact dates only; fuzzy dates go to XMP fields).
  - GPS.
  - XMP dc:description.
  - Keywords in IPTC:Keywords, `lr:HierarchicalSubject` and `digiKam:TagsList`, because
    Immich reads those and not dc:subject.
  - MWG-RS face regions.
  - Tool: exiftool via subprocess.

### Faces
- **FR-30** Detect faces on each oriented photo. The user can add, move or delete a face
  box.
- **FR-31** People: name, optional birth year. Each person has any number of face samples;
  each sample has a life stage (childhood / youth / adulthood / unknown).
- **FR-32** Stage suggestion: if the birth year and the photo year are known, suggest the
  stage from age (<13, 13–25, >25, editable thresholds). The user always decides.
- **FR-33** Recognition: for an unnamed face, rank people by best similarity over all their
  samples; show top suggestions with confidence. Accept, reject or pick another.
  Assigning one name to many visually different faces is normal and never an error.
- **FR-34** Every embedding stores its model id. Every sample stores a small face crop, so
  switching models re-embeds from the stored crops and keeps all tagging.
- **FR-35** People and samples persist through cleanup. The user can delete a person
  (with confirmation) or individual samples.

### Models
- **FR-40** Default models ship in the core image and run in-process: YuNet (detect),
  SFace (embed), MI-GAN (inpaint).
- **FR-41** Optional models run in a generic runner image, one container per model,
  chosen by env var. The runner downloads weights into its own volume on first start
  and shows the model's licence. The core only knows the runner URL; it never controls
  Docker.
- **FR-42** The settings page lists available and configured models, health status and
  licence.

### Export
- **FR-50** Targets: local folder (bind mount), SMB, FTP/FTPS, SFTP, and Immich (API key,
  `POST /api/assets`).
- **FR-51** Export the processed JPEG (quality setting); optionally also the lossless
  master (TIFF). The filename template uses date, place and sequence.
- **FR-52** For Immich, show a hint that face import must be enabled in Immich admin →
  Metadata Settings (v1.114+).
- **FR-53** Export is a background job with per-photo status and retries. A photo is marked
  exported only after the target confirms.
- **FR-54** Post-export cleanup policy (setting): `auto` (delete right after confirmed
  export), `manual` (mark exported, user clears), `after_days` (N days after export).
  Cleanup removes images and photo rows. It keeps people, samples and duplicate hashes.

### App
- **FR-60** One local password; set on first start, stored hashed.
- **FR-61** UI in English and Turkish, switchable; browser language as default.
- **FR-62** Platform support page in the app, the same matrix as the README: scan via
  eSCL, scan via USB, epsonscan2, mDNS discovery, optional model runners, per platform.
- **FR-63** Job queue view: scan, process, embed, export jobs with progress and errors.

## Non-functional

- **NFR-1 Platforms:**
  - linux/amd64 and linux/arm64 images.
  - Must run on a Raspberry Pi 4 GB (one worker).
  - Docker Desktop on macOS: import and manual-URL eSCL only (no USB, no mDNS).
- **NFR-2 Memory:**
  - Never hold a full 1200 dpi page as a float array.
  - Use pyvips for page I/O and a ~100 dpi preview for detection; crop from full res.
  - Peak RSS target ≤1.5 GB for a 1200 dpi A4 page.
- **NFR-3 Speed (targets, to be measured in m2):**
  - Pi 5: 600 dpi page with 4 prints, split + orient + colour ≤15 s.
  - x86: ≤5 s.
- **NFR-4 Offline:** all v1 features work with no internet once optional data
  (GeoNames packs, PMTiles) is downloaded.
- **NFR-5 Licensing:**
  - Everything shipped in the image is permissively licensed, or GPL used only as a
    separate program (exiftool, scanimage).
  - No non-commercial or unlicensed weights in the image.
  - No code copied from GPL or unlicensed crop tools.
- **NFR-6 Privacy:** no telemetry; faces and photos never leave the install except
  through a user-configured export or an explicitly enabled online geocoder or map.
- **NFR-7 Accessibility:** keyboard operable crop and face editors, visible focus, labels
  on all controls.
- **NFR-8 Data safety:** an interrupted job leaves no half-written export marked done;
  SQLite runs in WAL mode; the master crop is written before the raw scan is ever eligible
  for cleanup.
