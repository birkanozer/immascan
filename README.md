<p align="center"><img src="docs/brand/logo/lockup-on-light.svg" alt="ImmaScan" height="64"></p>

# ImmaScan

*Out of the shoebox, into the light.*

Self-hosted helper for digitizing old photos. Put several prints on a flatbed scanner, scan once, and ImmaScan splits them into separate photos, straightens and orients them, restores faded colour and dust, lets you add date, place and people (with local face recognition), writes it all into EXIF/XMP and exports to a folder, SMB, FTP/SFTP or Immich. Everything runs locally in a container on Linux, Raspberry Pi or macOS.

The name comes from Sumerian *imma*, "record, clay tablet".

<p align="center"><img src="docs/screenshots/review.png" alt="Review screen: a scanned portrait with its detected face, before/after slider, colour and dust controls, date and place fields" width="720"></p>

Version 1.0. Access is LAN only: no TLS, do not expose it to the internet. The screenshots show a synthetic scanner page with public-domain portraits ([sources](docs/screenshots/SOURCES.md)).

## What it does

1. **Scan or import.** Several prints on the glass, one scan (network scanners via eSCL, USB via SANE; add and name your scanners once in Settings, each with its own defaults), or drop JPEG, PNG and TIFF files in. Scans can go into albums, each with its own scan presets and a date and place for its photos. Split opens by itself when the scan is done.
2. **Split.** Prints are found, straightened, cut from the full-resolution scan and turned upright (faces vote on the orientation). You can fix every box by mouse or keyboard.
3. **Restore.** If you ask for it, faded colour and dust and scratches are repaired (colour correction is off by default so originals stay as scanned; switch it on for all, per scan or per photo, with every step adjustable under Advanced; colour sliders preview at once in the browser, earlier versions come back instantly, and a zoom and full-resolution loupe show the detail). The scan is never altered: settings are stored and the photo is re-rendered from the master crop.
4. **Describe.** Fuzzy dates ("summer 1975", "1970s", "c. 1960"), places from offline GeoNames packs and offline maps, descriptions; single or batch.
5. **People.** Local face detection and recognition, life stages from the birth year, suggestions from the names you already gave, and automatic tags (marked "auto" until you confirm them) for clear matches.
6. **Ready, export.** Mark photos ready (the Gallery shows them as they will be sent), then send them with EXIF/XMP/IPTC tags (date, GPS, description, keywords, face regions) to a folder, SMB, FTP/FTPS, SFTP or Immich. A photo counts as exported only after the target confirms it; cleanup afterwards keeps people, named faces and duplicate hashes.

<p align="center">
<img src="docs/screenshots/split.png" alt="Split screen with three detected prints" width="360">
<img src="docs/screenshots/review-dark.png" alt="Review screen in dark mode" width="360">
<img src="docs/screenshots/review-advanced.png" alt="Review screen with the Advanced colour section open" width="360">
</p>

English and Turkish UI, light and dark (follows the system), keyboard operable. A step-by-step guide with scanning tips is in [docs/user-guide.md](docs/user-guide.md).

## Quick start

Needs Docker with Compose. On Windows run the commands in WSL, or skip the `chown` line (Docker Desktop manages the permissions).

```sh
mkdir immascan && cd immascan && mkdir data export
sudo chown 10001:10001 data export       # the container runs as uid 10001
curl -fsSLO https://raw.githubusercontent.com/birkanozer/immascan/main/deploy/compose.yaml
docker compose up -d
```

Open <http://localhost:8470>, choose a password and log in. Do this right after the first start: until a password is set, anyone on your LAN who opens the page first can set it. `./data` holds the database, `secret.key` and the photos in progress; back it up if you care about your history. `./export` is where "Folder" export targets write.

Daily self-updates, tags and overrides: [deploy/README.md](deploy/README.md). To build the image yourself, use the repository's `compose.yaml` (`image: immascan:dev`) after `docker buildx bake core --load --set '*.platform=linux/amd64'` (`linux/arm64` on a Raspberry Pi). Settings are `IMMASCAN_*` environment variables (`IMMASCAN_PORT`, `IMMASCAN_LOG_LEVEL`, `IMMASCAN_TRUSTED_PROXIES`, `IMMASCAN_EXPORT_ROOT`, ...); `compose.yaml` documents the Linux host-network and USB variant.

Optional: the `worker` compose profile runs the heavy jobs (split, renders, faces, exports, map downloads) in a second container from the same image, so a job that runs out of memory never takes the web UI down; scans stay in the app container. Worth it on a Raspberry Pi with 4 GB or more, or with lots of face work; the default single container is unchanged. See [deploy/README.md](deploy/README.md#worker-container-optional).

## Models

| Model | Job | Licence | Where |
|---|---|---|---|
| YuNet | face detection, orientation | MIT | in the image |
| SFace | face recognition | Apache-2.0 | in the image (fetched at build, sha256-pinned) |
| MI-GAN | filling larger dust and scratch defects | MIT | in the image (fetched at build, sha256-pinned) |
| DINOv2 ViT-S/14 with registers (8-bit ONNX) | near-duplicate detection (turned, cropped or recoloured rescans) | Apache-2.0 | in the image (fetched at build, sha256-pinned) |
| InsightFace buffalo_l | optional, more accurate recognition | non-commercial | optional model-runner container: you read the licence and download the weights yourself |

Nothing is downloaded at run time unless you start the optional runner. Licence texts ship next to the weights.

## Privacy

Everything stays on your hardware and there is no telemetry. What does leave it: opening a map loads tiles from OpenFreeMap (online tiles are on by default; switch them off under Settings, Maps, ideally after downloading an offline region); Nominatim place search is off until you enter a server; and place packs (GeoNames) and offline map regions (Protomaps) are downloaded only when you start them. Face recognition produces biometric data of identifiable people, often relatives who did not agree to it. For a private family archive on your own hardware the household exemption applies (GDPR Art. 2(2)(c), KVKK Art. 28(1)(a)); if you run ImmaScan for others (a studio, an association) you are the controller and must get consent yourself. Erasure is built in: deleting a person removes their samples, crops and embeddings; Settings has "Delete all face data"; cleanup after export removes unnamed faces with their photo; the export option "Leave out face regions and person names" keeps names out of the files. This describes the software and is not legal advice.

## Platform support

| | Linux amd64 | Linux arm64 (Pi 4/5) | macOS Docker Desktop | Windows Docker Desktop |
|---|---|---|---|---|
| File import | yes | yes | yes | yes |
| eSCL network scan, by address | yes | yes | yes | yes |
| eSCL network scan, mDNS discovery | planned (host network) | planned (host network) | no | no |
| USB scan (free SANE backends) | yes (`/dev/bus/usb`) | yes | no | no |
| Epson Scan 2 driver, from Epson's files (Settings, Scanner drivers) | yes (USB, Wi-Fi) | pending (built from Epson's source, USB only) | no | no |
| Optional model runners | yes | yes (RAM permitting) | yes | yes |

- Both images (amd64 and arm64) build with the weights stage and pass `scripts/smoke.py` (import, split, ready, folder export); the arm64 run was under qemu on an amd64 host, not on a Pi.
- Verified on an Epson L3350: eSCL network scanning works up to 1200 dpi, as JPEG.
- The free SANE backends do not support the Epson L3350 over USB (USB id 04b8:1407). Epson's own driver does: add the official Epson Scan 2 files under Settings, Scanner drivers and run `docker compose up -d` (details in `deploy/README.md`). Verified on an L3350 with 6.7.94.0 on amd64: 600 dpi full bed, uncompressed 8-bit TIFF (5100 × 7020) with the driver's JPEG transfer switched off, about 100 s over USB and 110 s over Wi-Fi. ImmaScan never ships Epson's files; only files on a checksum allowlist are accepted.
- arm64 builds the driver from Epson's source in the `drivers` container (34 min under qemu on an amd64 host; no missing libraries, and it lists the L3350 over USB). A scan under qemu crashed inside the emulated USB transfer, so arm64 scanning still needs a check on a real Pi.
- USB scanning is verified with that driver; the container needs `devices: ["/dev/bus/usb:/dev/bus/usb"]` and `group_add` for the USB device group (see `compose.yaml`).
- The same matrix, plus what this install detects (architecture, SANE backends, USB bus, mDNS, scanners), is in the app under Settings, Platform support.

## Known limits in 1.0

- SMB, FTPS and Immich export have not been tested against real servers (folder and SFTP are covered by tests; folder by the container smoke test).
- Lossless master files sent with an export carry no metadata yet.
- The arm64 image was run under qemu only, never on a Raspberry Pi: Pi speed and memory are unmeasured.
- Orientation is a vote of detected faces; photos without faces are marked "orientation unsure".

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md); contributions need a sign-off and agree to its CLA. Development: a local server built from your working tree is `docker compose -f compose.dev.yaml up -d --build` (port 8480, data under `/data/immascan-dev`, see the header of that file); the gate is in `CLAUDE.md`; end-to-end tests (Playwright, axe) are `bun run build && bun run e2e` in `apps/web` (needs uv, Chrome and exiftool, see `apps/web/CLAUDE.md`); `scripts/smoke.py IMAGE [platform]` drives a built image through import, split and export.

## Licence

Source-available, PolyForm Noncommercial 1.0.0 (non-commercial use only). See [LICENSE.md](LICENSE.md).
