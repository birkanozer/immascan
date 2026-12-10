<p align="center"><img src="docs/brand/logo/lockup-on-light.svg" alt="ImmaScan" height="64"></p>

# ImmaScan

*Out of the shoebox, into the light.*

Self-hosted helper for digitizing old photos. Put several prints on a flatbed scanner, scan once, and ImmaScan splits them into separate photos, straightens and orients them, restores faded colour and dust, lets you add date, place and people (with local face recognition), writes it all into EXIF/XMP and exports to a folder, SMB, FTP/SFTP or Immich. Everything runs locally in a container on Linux, Raspberry Pi or macOS.

The name comes from Sumerian *imma*, "record, clay tablet".

**Status: m0 skeleton.** The container starts, you set a password and log in (English and Turkish UI); scanning and photo processing arrive in later milestones. Specs are in `plans/`, decisions in `docs/DECISIONS.md`. Access is LAN only: no TLS, do not expose it to the internet.

## Quick start

Needs Docker with Compose and buildx. Images are built locally until the repo goes public.

```sh
docker buildx bake core --load --set '*.platform=linux/amd64'   # linux/arm64 on a Raspberry Pi
mkdir -p data && sudo chown 10001:10001 data                    # the container runs as uid 10001
docker compose up -d
```

Open <http://localhost:8470>, choose a password and log in. Do this right after the first start: until a password is set, anyone on your LAN who opens the page first can set it. State lives in `./data` (`immascan.db`, `secret.key`); copy it if you care about your history. Settings are `IMMASCAN_*` environment variables (`IMMASCAN_PORT`, `IMMASCAN_LOG_LEVEL`, `IMMASCAN_TRUSTED_PROXIES`, ...); `compose.yaml` documents the Linux host-network and USB variant and the optional model runner.

## Run the published image

Release images are on GHCR (`ghcr.io/birkanozer/immascan`, amd64 and arm64) once the repo is public. [deploy/README.md](deploy/README.md) covers the install, the daily self-update (the compose file ships inside the image and is updated with it) and override examples. `compose.yaml` here stays the build-it-yourself example.

## Platform support

| | Linux amd64 | Linux arm64 (Pi 4/5) | macOS Docker Desktop | Windows Docker Desktop |
|---|---|---|---|---|
| File import | yes | yes | yes | yes |
| eSCL network scan, by address | yes | yes | yes | yes |
| eSCL network scan, mDNS discovery | planned (host network) | planned (host network) | no | no |
| USB scan (free SANE backends) | yes (`/dev/bus/usb`) | yes | no | no |
| epsonscan2 variant | pending verification (user-built) | no | no | no |
| Optional model runners | yes | yes (RAM permitting) | yes | yes |

- Verified on an Epson L3350: eSCL network scanning works up to 1200 dpi, as JPEG.
- The free SANE backends do not support the Epson L3350 over USB (USB id 04b8:1407); epsonscan2 is pending verification.
- The same matrix, plus what this install detects (architecture, SANE backends, USB bus, mDNS, scanners), is in the app under Settings, Platform support.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md); contributions need a sign-off and agree to its CLA.

## Licence

Source-available, PolyForm Noncommercial 1.0.0 (non-commercial use only). See [LICENSE.md](LICENSE.md).
