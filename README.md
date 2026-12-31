<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/logo/lockup-on-dark.svg">
    <img src="docs/brand/logo/lockup-on-light.svg" alt="ImmaScan" height="72">
  </picture>
</p>

<p align="center"><strong>Out of the shoebox, into the light.</strong></p>

<p align="center">
  <a href="https://github.com/birkanozer/immascan/releases"><img src="https://img.shields.io/github/v/release/birkanozer/immascan?sort=semver&filter=v*" alt="Latest release"></a>
  <a href="LICENSE.md"><img src="https://img.shields.io/badge/licence-PolyForm%20Noncommercial%201.0.0-blue" alt="Licence: PolyForm Noncommercial 1.0.0"></a>
  <a href="https://github.com/birkanozer/immascan/pkgs/container/immascan"><img src="https://img.shields.io/badge/image-ghcr.io%2Fbirkanozer%2Fimmascan-2496ED?logo=docker&logoColor=white" alt="Container image on GHCR"></a>
  <a href="#platform-support"><img src="https://img.shields.io/badge/platforms-linux%2Famd64%20%7C%20linux%2Farm64-informational" alt="Platforms: linux/amd64, linux/arm64"></a>
</p>

ImmaScan is a self-hosted helper for digitizing old printed photos. Put several prints on a flatbed scanner and scan once. ImmaScan splits the page into separate photos, straightens them and turns them upright. If you ask, it restores faded colour and repairs dust. You add dates, places and people (with local face recognition), and it writes everything into EXIF/XMP and exports to a folder, SMB, FTP/SFTP or Immich. It runs in containers on Linux (including Raspberry Pi) and on Docker Desktop for macOS and Windows.

The name comes from Sumerian *imma*, "record, clay tablet".

<p align="center"><img src="docs/screenshots/review.png" alt="Review screen: a scanned portrait with its detected face, before/after slider, tabbed tool panel and filmstrip" width="760"></p>

## Contents

- [Why ImmaScan](#why-immascan)
- [Features](#features)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Scanners](#scanners)
- [Workflow guide](#workflow-guide)
- [Optional parts](#optional-parts)
- [Platform support](#platform-support)
- [Privacy and security](#privacy-and-security)
- [Updating](#updating)
- [Troubleshooting](#troubleshooting)
- [Known limits](#known-limits)
- [Development](#development)
- [Contributing](#contributing)
- [Licence](#licence)

## Why ImmaScan

A shoebox of prints is a weekend of cropping, rotating and typing dates into a photo manager, one picture at a time. ImmaScan does the repetitive part (finding the prints, cutting, straightening, orienting) and makes the slow part fast: dates the way people remember them ("summer 1975", "1970s"), places from offline packs, faces named once and suggested afterwards. It is a staging area, not an archive. Photos come in, get described and go out to the archive you already use, and cleanup removes them once the target has confirmed the export. Everything runs on your own hardware, and online services are optional (see [Privacy and security](#privacy-and-security)).

## Features

- **Scan or import.** Several prints in one scan: network scanners via eSCL (AirScan), USB scanners via SANE, Epson Scan 2 from Epson's own files. Or drop in JPEG, PNG and TIFF files from any other tool.
- **Old CDs and DVDs.** Read home backup discs, scratched ones included, in a drive on the server or on another computer (Windows or Linux). A stopped or interrupted read goes on where it was. Their photos and videos come in with one click, each exact copy once, with the camera's date and place; photos without a file name are found on damaged discs too. All other files can be listed and downloaded.
- **Automatic split.** Prints are found, straightened, cut from the full-resolution scan and turned upright (face vote plus an orientation model). Every box can be fixed by mouse or keyboard.
- **Non-destructive restoration.** Optional colour restoration with every step adjustable, instant in-browser colour preview, dust and scratch repair from a mask you approve, zoom and a full-resolution loupe. The scan is never altered: settings are stored and the photo is re-rendered from the master crop.
- **Home videos.** The films of a video DVD or Video CD and the video files of a disc get a date, a place and names like photos, and ImmaScan can look for faces in them. They leave as MP4 or MOV with the same picture and sound, never recompressed.
- **Fuzzy dates.** `1975`, `summer 1975`, `12.06.1975`, `1970s`, `c. 1960`, in English or Turkish. No precision is invented.
- **Printed dates.** A date a photo lab printed on the white border ("JUN 74", "12.08.1983") is read and offered as a hint you apply or dismiss; it is never written by itself.
- **Places and maps.** Offline GeoNames place packs, favourites, a map picker with online or offline (Protomaps) tiles, and Nominatim search if you turn it on.
- **People.** Local face detection and recognition, life stages from a birth date (a year, a month and year, or a full date), suggestions, and automatic tags for clear matches that you confirm.
- **Duplicates.** Image hashes plus an image embedding catch rescans that are turned, cropped a little or recoloured, including photos exported earlier.
- **Albums and gallery.** Albums with their own scan presets and a date and place for their photos. The gallery shows finished photos as they will be exported.
- **Export with metadata.** EXIF/XMP/IPTC (date, GPS, description, keywords, face regions) to a folder, SMB, FTP/FTPS, SFTP or Immich, or as a download in the browser. A photo counts as exported only after the target confirms it.
- **Made for small hardware.** An arm64 image for Raspberry Pi 4/5, full-resolution work through pyvips instead of in-memory arrays, and an optional worker container that keeps heavy jobs away from the web UI.
- English and Turkish UI, light and dark theme (follows the system), keyboard operable.

<p align="center">
  <img src="docs/screenshots/scan.png" alt="Scan screen with scanner choice and import box" width="250">
  <img src="docs/screenshots/split.png" alt="Split screen with three detected prints" width="250">
  <img src="docs/screenshots/export.png" alt="Export screen with targets and photos to export" width="250">
</p>

The screenshots show a synthetic scanner page with public-domain portraits ([sources](docs/screenshots/SOURCES.md)).

## Quick start

You need Docker with Compose. On Windows, run the commands in WSL, or skip the `chown` line (Docker Desktop manages the permissions).

```sh
mkdir immascan && cd immascan && mkdir data export
sudo chown 10001:10001 data export       # the container runs as uid 10001
curl -fsSLO https://raw.githubusercontent.com/birkanozer/immascan/main/deploy/compose.yaml
docker compose up -d
```

Open <http://localhost:8470>, choose a password and log in. **Do this right after the first start:** until a password is set, anyone on your LAN who opens the page first can set it.

ImmaScan itself speaks plain HTTP. Keep it on your LAN and do not expose it to the internet; for HTTPS on the LAN, put it behind a [reverse proxy with TLS](#reverse-proxy-with-tls).

To get daily updates, install with the updater instead. It is also the installer. See [Updating](#updating).

To build the images yourself, use the repository's `compose.yaml` (`image: immascan:dev`) after `docker buildx bake core --load --set '*.platform=linux/amd64'` (`linux/arm64` on a Raspberry Pi).

## Configuration

`compose.yaml` ships inside every image, and the [updater](#updating) replaces it with the copy that matches the pulled image, so do not edit it. Your changes go in two files that are never touched:

- `.env`: values the compose file reads.
- `compose.override.yaml`: anything else (environment, user, ports, devices, memory limits). `!reset` and `!override` need Docker Compose 2.24 or newer.

### `.env`

| Key | Default | Meaning |
|---|---|---|
| `IMMASCAN_TAG` | `latest` | Image tag to run: `latest` (the release last promoted to `main`), `dev` (newest release build), `X.Y` (newest patch of a minor), `vX.Y.Z` (exact). |
| `COMPOSE_PROFILES` | unset | `worker` starts the optional [worker container](#worker-container). |
| `IMMASCAN_DISPATCH` | `api` | `worker`: the app runs only scans and leaves every other job to the worker. |
| `IMMASCAN_FACE_RUNNER` | `1` | `0` turns the [face recognition runner](#face-recognition-insightface) off. |
| `IMMASCAN_DISC_READER` | `1` | `0` turns the [CD and DVD reader](#old-cds-and-dvds) of the server off. |
| `IMMASCAN_ACCEPT_LICENCE` | empty | `true` accepts InsightFace's non-commercial licence without the UI (the runner records it and downloads). |

### Container environment (`compose.override.yaml`)

| Variable | Default | Meaning |
|---|---|---|
| `IMMASCAN_LOG_LEVEL` | `info` | `debug`, `info`, `warning` or `error`. |
| `IMMASCAN_TRUSTED_PROXIES` | empty | Reverse proxy IPs whose `X-Forwarded-Proto` is trusted (Secure cookie). |
| `IMMASCAN_MAX_UPLOAD_MB` | `500` | Largest upload accepted by the import box, in MB. |
| `IMMASCAN_LOW_MEMORY` | detected | `1` or `0` forces [low-memory mode](#raspberry-pi) on or off. Without it, the mode is on when the container's memory limit or the machine's memory is 1024 MB or less. A limit set further up (a systemd slice, a parent cgroup) is not seen: set `1` there. |
| `IMMASCAN_WORKERS` | `1` | Jobs run at once by one process; set it on the `worker` service. |
| `IMMASCAN_ORIENTATION` | unset | Forces the orientation model for photos without clear faces, `v1` or `v2`, over the choice in Settings > Orientation model (set it on the `worker` service too: with a worker the cuts run there, and Settings shows its value). Unset, Settings decides: by default a benchmark at the first start picks v2 when it takes under a second per photo on your machine, else v1. |
| `IMMASCAN_TARGET_<ID>` | unset | An export target declared here, with `_SECRET_FILE` / `_KEY_FILE`: see [Targets from the compose file](#targets-from-the-compose-file). |

```yaml
services:
  immascan:
    user: "1000:1000"                          # your uid:gid, so ./data and ./export need no chown
    environment:
      IMMASCAN_LOG_LEVEL: debug
      IMMASCAN_TRUSTED_PROXIES: "<proxy-ip>"
    mem_limit: 1536m                           # one container with every feature needs a little over 1 GB; 1g or less turns low-memory mode on
    ports: !override ["9000:8470"]             # another host port; keep the container side 8470
  ripper: {user: "1000:1000"}                  # the same: the disc reader reads a key the app writes
```

### Ports and volumes

| | Where | What |
|---|---|---|
| Port `8470` | `immascan` | Web UI and API (HTTP). |
| Port `8471` | `model-insightface` | Face recognition runner, reached over the compose network only; not published. |
| `./data` → `/data` | `immascan`, `worker` | Database, `secret.key`, photos in progress, driver uploads (`data/drivers/files/`). Back it up if you care about your history. |
| `./export` → `/export` | `immascan`, `worker` | Where "Folder" export targets write. |
| `drivers` (named volume) | `drivers` writes, `immascan` reads at `/drivers` | Epson Scan 2 as prepared from your files. It holds Epson's files: do not copy or share it. |
| `insightface` (named volume) | `model-insightface` writes, `immascan` and `worker` read at `/model-runner` | InsightFace weights once you accept their licence, the acceptance record and the runner's key (the app and the worker read only the key). |

`./data` and `./export` must be writable by the container user (uid 10001, or the `user:` you set). Give `ripper`, and `worker` if you use it, the same `user:` as `immascan`.

### Reverse proxy with TLS

For HTTPS, run [Caddy](https://caddyserver.com/) in front of the app with the two example files in the repository's `deploy/` folder ([`compose.proxy.example.yaml`](deploy/compose.proxy.example.yaml), [`Caddyfile`](deploy/Caddyfile)):

1. Save `compose.proxy.example.yaml` as `compose.override.yaml` next to `compose.yaml` (or merge it into the one you have) and `Caddyfile` next to it.
2. Set `IMMASCAN_HOST` in `.env` to the name you will open, for example `immascan.lan`, and make that name point to this host (your router's DNS or each device's hosts file).
3. `docker compose up -d`, then open `https://immascan.lan`.

The app then has no host port of its own: everything goes through Caddy on 443 (80 redirects). The app and Caddy share an internal `edge` network that nothing else joins, and the app trusts `X-Forwarded-*` only from Caddy's fixed address there (`IMMASCAN_TRUSTED_PROXIES`), so the session cookie is marked Secure and the login rate limit counts each device, not the proxy. `IMMASCAN_TRUSTED_PROXIES` must name only the proxy itself (never a subnet, a gateway or `*`): whatever it lists can claim any client address and HTTPS. Caddy issues the certificate from its own authority (`tls internal`): install its root once on each device, from `docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt .`. If you have a certificate of your own for the name, use it instead (`tls <cert> <key>` in the Caddyfile, files mounted into the `caddy` service). Do not switch to Let's Encrypt by deleting the `tls` line: that needs ports 80 and 443 reachable from the internet, and ImmaScan is a single-user app meant to stay on the LAN.

## Scanners

Add each scanner once under **Settings > Scanners**: give it a name and its defaults for resolution, colour mode and automatic colour correction. The Scan page then only asks which scanner to use. What this install can reach (architecture, SANE backends, USB bus, mDNS, scanners) is under **Settings > Drivers & platform**.

### One scanner, several ways in

One physical scanner is one card under Settings > Scanners, however many ways reach it: USB through Epson Scan 2, USB through an open-source SANE backend, or Wi-Fi through eSCL. The card lists its ways in the order a scan tries them: the maker's driver over USB first, then other SANE devices, then Wi-Fi; the first is marked "preferred", the others "backup". The order is fixed.

- **Automatic merge:** a detected device or an eSCL address that reports the same serial number as a scanner you already added becomes another way of that scanner, not a new one. Nothing is merged on a model name alone.
- **After the upgrade:** ways added before this version usually have no stored serial, so merge each pair once with "These are the same scanner". Ways added from now on merge automatically by serial.
- **Manual merge:** if two cards are one scanner but report no serial, press "These are the same scanner" on one of them, pick the other, and choose whose name and defaults stay. Scans already made stay.
- **Remove:** each way has its own Remove button; removing the last way removes the scanner (after a confirmation).
- **Fallback:** a scan moves to the next way only when the device cannot be reached or is not found on that way (for example it is switched off at the USB side, or unplugged). A scan that fails for another reason, such as an empty platen, does not fall back. If a resolution is not offered by the way that is used, the nearest one is used. The Scan page shows which way answers now, and every scan says which way it went and which one was not reachable.
- **No silent loss:** many scanners give JPEG only over Wi-Fi, and lossless TIFF over USB. When the output format is TIFF or PNG (see [Export](#7-export)) and the scanner has a lossless way, a scan does not fall back to a JPEG-only way: it stops and says so.

### Network scanners (eSCL / AirScan)

Network scanners that speak eSCL work from every platform. Add one by address under Settings > Scanners, for example `https://<scanner-ip>/eSCL`. Only addresses on your local network are accepted. Scanners usually have a self-signed certificate: ImmaScan then asks whether to trust it, for this scanner only. With the host network on Linux (see `compose.yaml`), Settings > Scanners also lists the eSCL scanners that answer mDNS on your network (under "Found on your network"); adding one still asks about its certificate like a typed address. On Docker Desktop, or on Linux without the host network, add scanners by address.

### USB scanners (SANE)

USB needs Linux; Docker Desktop has no USB passthrough. Pass the bus through in `compose.override.yaml`:

```yaml
services:
  immascan:
    volumes: ["/dev/bus/usb:/dev/bus/usb"]   # the live bus
    device_cgroup_rules: ["c 189:* rmw"]     # USB devices only; never `privileged`
    group_add: ["7"]                         # gid of the group that owns /dev/bus/usb/*/* (lp here)
```

Earlier versions of this page used `devices: ["/dev/bus/usb:/dev/bus/usb"]`. Replace it: it copies the list of devices once, when the container starts, so a scanner that is switched on or plugged in later is not found until a restart, and scans go over Wi-Fi instead.

Find the gid with `ls -ln /dev/bus/usb/*/*` while the scanner is connected. Scanners supported by the free SANE backends then show up under "Detected scanners" in Settings > Scanners, ready to add with one click.

### Epson Scan 2

Settings > Drivers & platform lists scanner brands with their own Linux drivers and links each to its official driver site. Epson Scan 2 is supported; HP (HPLIP), Canon (ScanGear MP) and Brother (brscan) are planned and need testing with users who own those scanners. Most network scanners of every brand already work through eSCL, and many USB scanners through the free SANE backends, without any driver from this page.

Some Epson scanners work only with Epson's own driver, for example the EcoTank L3350 over USB. ImmaScan cannot ship that driver, so you add the official files yourself:

1. Download Epson Scan 2 from Epson's download center (search for your scanner model, pick the Linux download); Settings > Drivers & platform links it, names the newest version ImmaScan knows, and shows which file your scanner needs: it sees an Epson scanner plugged in over USB (by its USB id, before any driver is installed) or added under Settings > Scanners (by model name, for the models ImmaScan's list knows, such as the L3350), and lists which versions support it. An older version that lacks your scanner is still accepted, with a warning. Do not unpack the file: on Windows, Explorer opens a `.tar.gz` like a folder, so drag the downloaded file itself. On Linux amd64 use the `.deb` bundle, which also has the Wi-Fi plugin. On arm64 use the source tarball (USB only; arm64 scanning is not yet verified on a real Pi).
2. Drop the file on Settings > Drivers & platform. Only files on a checksum allowlist are accepted (Epson Scan 2 6.7.94.0 and 6.7.80.0; on amd64 also the core and plugin `.deb` from inside the bundle), and they are kept in `./data/drivers/files/`. With files of several versions, the newest is used. For Wi-Fi scanning, accept Epson's licence on that page (the non-free plugin is installed only then) and add the scanner's IP address there.
3. Wait a few seconds: no command is needed. The `drivers` service (image `immascan-drivers`: no network, no Epson files inside, it sees only the uploads, read-only, and writes only the `drivers` volume) runs next to the app, notices the new file and unpacks the packages into the `drivers` volume; the page follows it. On arm64 it builds the driver from source instead, once per version, which takes tens of minutes on a Pi. The running app uses the driver at the next scan, without a restart. A recreated or updated container keeps the prepared driver; it prepares again only when the files, the licence choice or the image version change.
4. Add the scanner under Settings > Scanners, where it appears under "Detected scanners".

If preparation fails, the app keeps running. Settings > Drivers & platform shows the end of the log and a "Retry preparation" button. A failure is not retried on its own; a new image version or changed files prepare again. If the page says the drivers service has not picked up a change, the service is not running (for example after an update that kept an old compose file): run `docker compose up -d`.

### Resolution and scanning tips

- **600 dpi** for prints up to about 10 × 15 cm, **300 dpi** for larger prints or when the scanner or the Pi is slow.
- **1200 dpi is rarely worth it.** Old prints hold little detail beyond 600 dpi. A full A4 page at 1200 dpi needs a lot of memory, and a network scanner can take around 8 minutes for it.
- **Put a dark sheet over the prints** (black card or a dark cloth instead of the white lid). Prints with white borders or sky then stand out clearly. White borders on a white lid still work most of the time, but touching or low-contrast prints need more manual fixing.
- **Leave gaps:** about a centimetre between prints and a few millimetres from the glass edge.
- **Scan in colour**, even black-and-white prints: paper tone and fading are information the restoration uses.
- **Clean the glass and the prints** (a blower, then a soft brush). Dust you remove now is dust you do not have to repair later.

## Workflow guide

### 1. Scan or import

On the **Scan** page, pick the scanner (the page remembers the last one). Its defaults are filled in and can be changed for this scan, the output format too. The page shows how the scanner is connected now (for example "USB · Epson Scan 2") and warns when it does not answer over the better connection. Press Scan. A scan keeps running when you open another page: the header shows how many jobs are running, and the Scan page shows the running scan again when you come back. No scanner? Drop JPEG, PNG or TIFF files in the import box; a scan from any other tool goes through the same steps.

The raw scan is kept as received until all its photos are exported, so you can always go back and re-cut. When the scan finishes, a background job finds the prints. If the Scan page is still open, it then opens Split for that scan; turn this off under Settings > General, Workflow.

### Albums

Optionally pick or create an album at the top of the Scan page before you scan or import. Otherwise photos go to the **Default** album, which always uses the global settings.

- **Presets.** On the Albums page, an album can preset the scanner, resolution, colour mode, automatic colour correction, the restoration preset, the output format and whether Split opens after a scan.
  - For a scan, the choice made on the Scan page wins, then the album's preset, then the scanner's defaults, then the global setting.
  - The restoration preset is either "Picked per photo" or a fixed one, such as Sepia for an album of brown prints. With automatic restoration on, a fixed preset is applied to every new photo instead of the automatic pick. With it off, nothing is applied, and the fixed preset is only where the preset picker starts. Without an album choice, the setting next to "Restore photos automatically" applies.
- **Date and place.** An album's date and place fill only photos whose date or place is empty. A value you type on a photo is never overwritten. Values that came from the album follow it when you change it; exported photos stay as they were.
- **Moving photos.** In Review, move the photo (or the selected ones) to another album from the **Details** tab while they are still in review. Values from the old album are swapped for the new album's, yours stay, and nothing is processed again.
- **Deleting.** Deleting an album moves its photos to Default with their dates and places.

### 2. Split

Open **Split** from the recent scans on the Scan page. Boxes show what was found.

- **Mouse.** Drag a box to move it, a corner to resize it, the round handle to rotate it.
- **Keyboard.** Tab to a box. The arrows move it, Shift+arrows resize it, `[` and `]` rotate it, and Delete removes it.
- **Buttons.** "Add box" adds a missed print. "Re-detect" starts over; it asks first.

**Accept → Review** cuts the photos from the full-resolution scan. You can come back from Review ("Edit split") and re-cut; photos you did not touch are not cut again.

### 3. Review

**Review** is a single-window photo editor. On desktop, the photo fills the left, a tool panel with an icon row of tools (**Colour**, **Dust**, **Details**, **Faces**, **Crop / Rotate**) sits on the right with **Ready ✓** pinned below it, and a filmstrip runs underneath; on a phone, the photo and its compare bar stay pinned at the top (about 40 % of the screen, the side labels on the photo) with the tool row stuck below them while the panel scrolls, above the `‹ Ready ✓ ›` bar. Move between photos with the filmstrip, `‹`/`›` or the arrow keys.

- **Orientation and split.** `[` and `]` (or the **Crop / Rotate** tab, which also links to "Edit split") rotate by 90°. An "Orientation unsure" chip (on a phone a short "⚠ Orientation" pill; tap it for the whole text) overlays the top-left of the photo when neither the faces nor the orientation model gave a clear answer; check those.
- **Compare.** Drag the handle on the divider to compare any two looks against **Now** on the right: pick **Original**, **Pinned A** (store any look with **Pin as A**; clears when you switch photos or change crop or rotation) or **Before last change** on the compare bar, or hold `\` to see the left side. Toggle **Alternate** to crossfade between the two sides every 2.5 s (hard cut with reduced motion). One-line side labels show a `+N` chip that lists the differing settings, and looks with local contrast get a preview from the server. **Show what changed** (or `D`) circles the one or two regions that changed most between whichever two sides are compared — including local contrast — and says "No visible difference" when nothing stands out.
- **Zoom and loupe.** Zoom with the mouse wheel, a pinch, the + and − buttons or the `+`/`-` keys. Drag to pan; `0` or Fit shows the whole photo. The loupe (`L`) is a lens that follows the mouse or finger over the photo at full resolution; with the photo focused, the arrow keys move the loupe point.
- **Colour.** In the **Colour** tab, photos stay as scanned by default. "Restore colour" restores the photo with a **preset**, picked from the strip of preset buttons: tap one to apply it, or press and hold it to preview it on the photo without applying it:
  - **Faded colour:** evens out fading and the cast it leaves.
  - **Strong colour cast:** for heavy yellow, orange, red or magenta shifts, including a dye that faded more than the others. It balances the colours over the whole picture, so it also takes a scene's own warm or cool tint.
  - **Black and white:** neutral grey, full contrast.
  - **Sepia:** restores contrast and keeps the tone.
  - **Dark or underexposed:** also lifts the midtones of a print that stays dark after its levels are fixed (printed too dark, whites still white). On a print that is not dark it gives the same picture as Faded colour. You pick this one yourself; automatic restoration never does.

  When two presets give the same picture on a photo, the later button says so ("Same as Faded colour on this photo").

  "Keep the print's tone" works with every preset: it fixes only the levels and leaves the colour balance alone. Sepia keeps the tone by default; untick it to turn a sepia print neutral grey. **Keep print tone** in Settings > General (and per album) sets the starting point for new photos: "Per preset" (the default), "Always" or "Never" (which also turns Sepia grey). The photo's own switch in Review wins, and photos cut earlier keep their settings. There is a strength slider, and "Local contrast" adds punch.
- **Automatic restoration.** To let ImmaScan decide for new photos, turn on "Restore photos automatically" in Settings. Each newly cut photo then gets the preset that suits it, applied at once, or nothing when it looks fine. Review says which preset was chosen and why, and the Compare slider shows it against the original; switch the preset or turn it off if you prefer. The Scan page can override the setting for one scan or import. See [How automatic restoration chooses a preset](#how-automatic-restoration-chooses-a-preset).
- **Advanced colour.** This collapsed section shows every restoration step with the value worked out for this photo and its preset: black and white point, neutral balance, red/green/blue midtones, lightness levels, midtone lift and the local-contrast limit. A preset is just a set of starting values for these steps. Move a slider to override a step, press Auto to hand it back, or press "Reset to automatic" for all of them. Colour sliders preview at once in the browser.
- **Versions.** Recent processed versions are kept, so switching a setting back shows at once. Settings > General, Workflow says how long a finished photo keeps them (default 5 days).
- **Dust and scratches.** In the **Dust** tab, this is off by default. Turn it on and ImmaScan draws a mask of specks and hairs. Brush areas away or add them (mouse, touch or keyboard), then save and approve. Only the approved mask is filled. To skip this for new photos, turn on "Remove dust automatically" in Settings: each newly cut photo then gets its mask found and applied at once, and you can still edit it or turn it off here. A photo you cut again starts from the setting again. Zoom with the wheel, a pinch, the − / + / Fit buttons or `Z` / `Shift+Z` / `0`; pan with the middle mouse button or the **Move** button.
- **Duplicates.** A chip over the photo warns when it looks like one you already have, here or exported earlier, and says why (same image hash, or a similar picture). Nothing is deleted for you.
- **Delete and move.** **Delete** (in Details, or in the Gallery) removes the photo or the ticked ones after a confirm; named faces stay in People. A photo that is still being processed or has an export waiting cannot be deleted yet. Photos that are not exported, ready ones included, move to another album with **Move**.

All of this is stored as settings and re-rendered from the master crop, so undoing just means changing the setting back.

#### How automatic restoration chooses a preset

When automatic restoration is on, ImmaScan measures each new photo once, on a copy of about one megapixel and only inside its paper border. It then takes the first rule below that holds. The measurements are in CIELAB: lightness L from 0 to 100, and colour as a\*/b\*.

| Measurement | What it means |
|---|---|
| Lightness | The mean L of the picture. |
| Whites | The 99th percentile of L: how white the lightest tones still are. |
| Colour | The mean chroma: how colourful the picture is. |
| Tone, tone hue | The chroma and hue angle of the mean a\*/b\*: how strongly the whole print leans to one hue, and to which. |
| Hue spread | How far apart the hues of the coloured pixels are: 0 for one hue, about 0.5 for a normal colour scene. |
| Colour variety | The mean a\*/b\* distance from the overall tone: the print's own colours under that tone. |
| Colour across the tone | The mean a\*/b\* distance across the tone's hue: a toned print's colours lie on its hue (only their strength varies), a yellowed colour print's do not. |

| # | Rule | Preset | Reason shown |
|---|---|---|---|
| 1 | Lightness below 32 | Faded colour (never Dark: nothing is lifted) | "A dark print: faded-colour correction" |
| 2 | One hue (spread below 0.1, variety below 13 and colour across the tone below 4.5), and either colour from 40 or a tone from 12 outside the sepia hues (40°–100°) | Strong colour cast | "The whole picture leans to one hue" |
| 3 | One hue, a tone from 6.5, hue between 40° and 100° | Sepia, tone kept | "One brown tone … a sepia or toned print" |
| 4 | One hue, any other case (almost no colour, or a faint tone) | Black and white | "Almost no colour, or only a faint tone" |
| 5 | A colour picture with a tone from 12 | Strong colour cast | "The whole picture leans to one hue" |
| 6 | Whites below 87.5 with colour below 20 | Faded colour | "The colours faded and the whites went grey" |
| 7 | A fade score from 0.09: blacks lifted and colour channels drifted apart, or a yellowed paper border | Faded colour | "The blacks lifted and the colour channels drifted apart, or the paper border yellowed" |
| 8 | Anything else | none: the photo stays as scanned | "No correction needed" |

Dark prints get Faded colour because it looked better than the Dark preset on the dark test prints (user review, 2026-12-14). A toned dark print is neutralised the same way. The midtone lift is never applied automatically. Faded colour's levels stretch still brightens a dark picture that has no light tones at all, because it stretches the lightest tones to white. To lift the midtones, pick Dark or move the Midtone lift slider. Review shows the reason with the photo's own numbers.

**How the thresholds were set.** They rest on a small real set: 51 openly licensed archive scans (7 faded colour, 6 strong cast, 5 colour prints in good condition, 12 black and white, 12 sepia, 9 dark), listed in `reports/20261214_0357_restore-presets/`, plus synthetic aged prints in the tests. The thresholds were fitted on that set, so these counts are in-sample and flatter the rules:

- The 5 good colour prints all get no correction.
- Faded colour prints: 4 of 7 are found. 2 had already been levelled by their uploader and are left alone; 1 strongly magenta slide counts as a cast.
- Strong casts and sepia prints: all are found.
- Black-and-white prints: 10 of 12 are found. 2 warm-toned ones count as sepia and keep their warmth.
- Dark prints: 8 of 9 are recognised as dark and given Faded colour.

**Synthetic aged prints.** These have a ground truth, unlike the real scans. The tests age a test scene and a public-domain photo the way each print type ages, then restore them with the matching preset (`apps/api/tests/aged.py`; numbers in `reports/20261217_0727_presets/synthetic.csv`).

| Print type | Aged | Its preset | Faded colour | What automatic restoration applies |
|---|---|---|---|---|
| Faded colour | 9.4, 12.5 | 0.7, 1.5 | 0.7, 1.5 (the same preset) | 0.7, 1.5 |
| Yellowed (Strong colour cast) | 22.0, 21.5 | 1.3, 2.2 | 0.6, 1.4 | 1.3, 2.2 |
| Magenta (Strong colour cast) | 27.0, 24.7 | 2.3, 2.3 | 0.6, 1.4 | 2.3, 2.3 |
| Dye fade (Strong colour cast) | 22.2, 21.3 | 5.2, 4.6 | 10.9, 7.3 | 5.2; the portrait 12.0 (picked as Sepia, tone kept) |
| Black and white | 7.8, 12.9 | 4.2, 0.2 (colour left 0.03) | 4.4, 1.2 (colour left 0.5) | 4.2, 0.2 |
| Sepia, tone kept | 11.5, 15.7 | 5.2, 4.3 | 17.3, 14.6 | 5.2, 4.3 |
| Sepia to neutral | 12.6, 19.3 | 3.7, 0.2 (colour left 0.04) | 4.5, 1.4 (colour left 2.1, 0.6) | 18.0, 12.4 (automatic keeps the tone) |
| Underexposed (Dark) | 31.1, 26.0 | 0.9, 1.2 | 0.9, 1.7 | 0.9, 1.7 (dark prints get Faded colour) |
| Printed too dark (Dark) | 20.7, 12.3 | 3.4, 3.1 | 20.7, 11.2 | 20.7 (Faded colour); the portrait 12.3 (nothing applied) |

Mean CIE76 ΔE to the clean picture, scene and photo, from `synthetic.csv`. Read it honestly:

- **Where a preset beats Faded colour:** only where it does something Faded colour cannot, and the tests check exactly that. Black and white and Sepia to neutral take all colour out, Sepia keeps the tone, Strong colour cast undoes a dye fade (5.2 and 4.6 against 10.9 and 7.3), and Dark lifts a print printed too dark (3.4 and 3.1 against 20.7 and 11.2).
- **What Strong colour cast costs:** on a cast that Faded colour already removes (linear yellowed or magenta), it lands 0.7–1.8 further away, because it also takes the scene's own overall tint.
- **Dark on a plain underexposure:** the same as Faded colour on the scene, slightly better on the photo. Automatic restoration still never picks Dark (user choice, 2026-12-14).
- **The automatic misses:** the dye-faded portrait is taken for Sepia and keeps its tone (ΔE 12.0), and the portrait printed too dark is not dark enough by mean lightness, so nothing is applied. Before and after numbers for both presets, on these prints and on the real scans: `reports/20261217_0727_presets/`.

Expect misses on prints unlike these. The known trade-offs:

- **Warm black and white.** A black-and-white print with a warm paper tone may be treated as sepia; its warmth is kept.
- **Orange or yellow colour prints.** A colour print gone uniformly orange or yellow is told from a sepia print by its colours leaving the tone's hue. One with almost no colour of its own left still looks like a sepia print, and its tone is kept. Pick Strong colour cast for it.
- **Cyanotypes and other blue- or green-toned prints.** Strongly toned ones (tone strength from 12) count as a colour cast, faint ones as black and white; either way the tone is neutralised. Tick "Keep the print's tone" to keep the blue.

On 129 more archive scans, mostly 19th-century albumen prints and cards, the rules chose Sepia 103 times, Black and white 13, Faded colour 8 (6 of them as dark prints) and nothing 5. These scans are not labelled; the picks were checked only roughly by eye. One threshold, the colour from which a one-hue print counts as a cast (40), was raised after looking at these scans, so they are not clean evidence either.

### 4. Date, place and maps

**Date.** In the **Details** tab, type a date the way you would say it: `1975`, `summer 1975`, `12.06.1975`, `1970s`, `c. 1960`, in English or Turkish. The line below shows how it was understood. Exact dates, months and years become real date tags; seasons, decades, ranges and "circa" are written as a keyword. Date and description save automatically when you leave the field (with an **Undo** button), and an invalid date stays until fixed.

**Printed on the print.** Many lab prints carry a date (and sometimes a place or the lab's name) on their white border. After a cut, ImmaScan reads the border with a small text-recognition model (PP-OCR, Apache-2.0, in the image) as a background job that runs after the other waiting work, about half a second per photo on a PC. A date it is sure of shows above the date field as "Printed on the print: JUN 74 → June 1974" with **Use this date** (saved like a typed date, with **Undo**); other printed words are buttons that search places for that text. **Dismiss printed text** removes the hint. Nothing is written without you, and a photo cut again is read again. Only text on a light paper border is read, not text inside the picture or on a black border. A month or a full date is offered, never a bare year such as `1974` (it could be the lab's order number). Numbers are read day first (`12.08.83` is 12 August), US order only when day first is impossible (`08/25/83`).

**Place.** The **Details** tab combines place search, suggestions and the map in one panel. Picking a place saves at once with **Undo**. Places come from several sources:

- favourites (listed first)
- GeoNames packs you install under Settings > Places & maps (typing filters offline and shows results as markers on the map; arrow keys step through them and pan the map)
- clicking the map, which looks up the nearest known place (from an installed pack first, then Nominatim if enabled, offering to download that country's pack) or dragging the pin / typing coordinates
- Nominatim ("Search online"), if you turn it on

**Maps.** The map loads online tiles from OpenFreeMap by default. Under Settings > Places & maps you can download offline regions (by country, a drawn area or coordinates) and switch the online tiles off.

**Several photos at once.** For photos from the same afternoon, select them in the filmstrip (Shift/Ctrl-click on desktop, or **Select** on a phone) and edit them together in the **Details** tab. Only the fields you write are applied, and **Undo** restores each photo's previous value.

### 5. Faces and people

Faces are found automatically, in Review's **Faces** tab and on the **People** page.

- **Naming.** Click a box to name it, or press F to add a box by hand. Boxes can be moved, resized and deleted; **Undo** (or Ctrl+Z) reverts a box move or resize.
- **Life stages.** Give a person a birth date, as a year, a month and year, or a full date, and each photo's date gives a life stage (childhood, youth, adulthood; the ages are in Settings). When both dates have a month, the age counts whether the birthday had passed; otherwise it counts by year.
- **Suggestions.** Once a few faces are named, the others are suggested ("likely", "maybe").
- **Automatic tags.** A clear match ("likely" or better) is tagged automatically and marked "auto". This happens when a face is found and right after you name someone; their other photos that are not exported yet are searched in the background. Press Confirm, "Not this person" (remembered for that face), or pick another person. Settings > General, "Automatic face tags" changes the bar or turns this off.

Only names you set or confirm are used to recognise faces. Automatic tags are written on export like the others. For harder cases there is a more accurate model to switch on: see [Face recognition (InsightFace)](#face-recognition-insightface).

### 6. Ready and gallery

**Ready ✓** (Ctrl+Enter) moves the photo to Export. It never waits for a date, place or names. You can also select several photos in the filmstrip and mark them ready together. "Ready" in the view switch lists them again, and "Back to review" undoes it.

The **Gallery** shows ready and exported photos as they will be sent, by album; click one to see it large. "Back to edit" under a ready photo opens it in Review again. Exported photos stay as they were sent.

### 7. Export

**Without a target:** choose "This computer (download)" on the **Export** page to download the ticked photos in the browser, up to 50 at once. The app prepares the files and then shows a Download link: one file as it is, more as one ZIP. The format, master and names options below apply here too. The prepared files are removed after about 6 hours. A download does not count as an export, because the app cannot know that your browser saved the file: the photos stay "ready", and cleanup does not remove them. Videos cannot be downloaded this way yet.

To send photos somewhere else, add a target once:

- **Folder:** a folder below the mounted export folder (`./export`). If `./export` is not mounted, the page says so.
- **SMB share**, **FTP / FTPS**, **SFTP**: for SFTP the host key is pinned on first connect and shown. SFTP can log in with a private key instead of a password: paste an RSA, ECDSA or Ed25519 key in OpenSSH, PEM or PKCS#8 form (what `ssh-keygen` makes works). DSA keys and security-key types (`ed25519-sk`, `ecdsa-sk`) are refused. With a key, the password field is the key's passphrase; leave it empty if the key has none.
- **Immich:** server URL and API key. Enable face import in Immich if you want the names.

Passwords and keys are stored encrypted and are never shown again. "Test connection" checks the target. **Edit** changes a target's name and settings. A stored password or key shows "Stored" and stays as it is unless you type a new one. If you point the target at another server, user or share, enter the password (or paste the key) again.

Then choose the photos (ready ones are preselected) and the file format. "As set for the album or scan" is preselected: each photo goes out in the format chosen for its scan, else the one of its album, else JPEG. Or pick one format for the whole send: JPEG (with its quality), or TIFF or PNG, which are lossless and made from the master with your edits applied (8-bit). A retry keeps the format of the first try. Also choose whether to send the master as well and whether to leave out face regions and names, then press Export. Both files carry the date, place, description and keywords. The master copy also carries the names and its rotation, but no face regions, because it is not turned. Each photo has its own status, and failed ones can be retried.

Photos from discs go out as their original files, so format, quality and master apply only to those you corrected; to [videos](#videos-from-a-disc) they never apply. A photo that Immich already has keeps the file name of its first upload there, also when a retry sends it under a new one.

#### Targets from the compose file

A target can also be declared in `compose.override.yaml`, with its password or key as a [Docker secret](https://docs.docker.com/compose/how-tos/use-secrets/) file instead of the UI:

| Variable | Meaning |
|---|---|
| `IMMASCAN_TARGET_<ID>` | The target as JSON: `{"kind": "sftp", "name": "NAS", "config": {...}}`, with the same config fields as the UI (`kind` is `folder`, `smb`, `ftp`, `sftp` or `immich`). |
| `IMMASCAN_TARGET_<ID>_SECRET_FILE` | File with the password, Immich API key or key passphrase (one trailing newline is ignored). |
| `IMMASCAN_TARGET_<ID>_KEY_FILE` | SFTP only: file with the private key. |

```yaml
services:
  immascan:
    environment:
      IMMASCAN_TARGET_NAS: '{"kind": "sftp", "name": "NAS", "config": {"host": "nas.lan", "username": "photos", "path": "inbox"}}'
      IMMASCAN_TARGET_NAS_KEY_FILE: /run/secrets/nas_key
    secrets: [nas_key]
secrets:
  nas_key:
    file: ./nas_key            # owned by the container user (uid 10001 or your user:), chmod 600
```

The app reads them at start and stores the secrets encrypted like typed ones, so the worker needs none of this. The Export page marks these targets "Set up in the compose file": they cannot be edited or deleted there, so their secret always goes to the server the file names. Restart the app after a change. A declaration that is wrong is skipped and the log says which `<ID>` and why (never the secret). Remove the variable and the target becomes an ordinary one you can edit or delete.

The SFTP host key of a declared target is pinned on first connect like any other and kept across restarts. If the server's key changes on purpose (new NAS, reinstall), "Test connection" says the host key does not match. Check the new fingerprint on the server (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`), put it in the declaration's config as `"host_key": "SHA256:..."` and restart the app.

### 8. Cleanup

The policy under "Cleanup after export" (on the Export page and in Settings > General) decides what happens to exported photos and their raw scans:

- delete right after a confirmed export
- keep them until you clear them
- delete them some days later

People, named face samples and duplicate hashes always stay. Unnamed faces go with their photo.

### Where things are

- **Jobs** lists background work (splitting, rendering, faces, exports) with its status, newest first; filter it by status or kind and load older ones with **Load more**. Long jobs (exports, cleanup, re-embedding faces) show how far they are. A failed job shows what went wrong, with a Retry button.
- **Settings** has these tabs:
  - **General:** workflow, appearance (light, dark or as the device), automatic restoration and its default preset, automatic dust removal, orientation model (with its benchmark), cleanup after export, life-stage ages, automatic face tags, faces in videos, models, face data.
  - **Scanners**
  - **Drivers & platform:** what this install detects, scanner drivers and the support matrix.
  - **Places & maps:** place packs, offline map regions, online map and search settings, and favourites.
- **Language** (EN/TR) is in the header. The theme follows your device unless you pick light or dark in Settings > General (kept in this browser).
- **Help** for a setting is behind the (i) next to it: hover, tap or focus it; Escape closes it.

## Optional parts

### Face recognition (InsightFace)

The built-in face recognition (SFace) ships in the image. For harder cases (old, small or blurred faces) the compose file also runs InsightFace in a separate container, `model-insightface`. **Its weights have a non-commercial licence**, so no image contains them: the runner starts empty and idle, and downloads them only after you accept that licence.

1. Open **Settings > General, Models**. The runner is already listed (the app finds it at `http://model-insightface:8471` by itself), with status "Not downloaded".
2. Read the licence text shown there (InsightFace's own words, with a link to their source) and press **Accept and download**. The runner records your acceptance in its volume, then downloads the weights, pinned by address, size and sha256; a file that does not match is deleted and the status says so.
3. The status shows the download with a progress bar, then "Ready". Select **Use for recognition**: every stored face crop is re-embedded with InsightFace in the background. Names, samples and the SFace data stay, so you can switch back at any time.

| Pack | Network | Download | Default on |
|---|---|---|---|
| buffalo_l | ArcFace ResNet-50 (w600k_r50) | 174 MB | amd64 |
| buffalo_s | MobileFaceNet (w600k_mbf) | 14 MB | arm64 (Raspberry Pi) |

- **Pack.** The **Pack** menu next to the runner switches between buffalo_l and buffalo_s (same licence, no second acceptance). The runner downloads the other pack, keeps one pack's weights at a time, and if the runner was in use every crop is re-embedded once the new pack is ready; vectors of the previous pack stay in the database. `IMMASCAN_MODEL` on the service sets the pack when none was chosen in Settings.
- **Status.** Not downloaded (licence not accepted), Downloading (with progress), Ready, or Error with the reason and **Download again**.
- **Remove weights** deletes the weights and your recorded acceptance from the runner's volume (it is refused while the model is in use). Face samples, names and recognition data stay; to use it again, accept and download once more. With `IMMASCAN_ACCEPT_LICENCE=true` the runner accepts again at its next start.
- **Off.** `IMMASCAN_FACE_RUNNER=0` in `.env`, then `docker compose up -d`. Idle and without weights it needs little memory (see Platform support), so it is on by default.
- **Isolation.** No host port is published; the container runs as uid 10001 with a read-only root file system, all capabilities dropped and no new privileges. The app recognises its own runner by a key the runner keeps in the `insightface` volume (the app and the worker read it, read-only); it sends face crops only to a runner that proves it holds that key, and the key itself never crosses the network.
- **Elsewhere on your LAN.** A runner on another host can be added by address (`http://<host-ip>:8471`); accept its licence there with `IMMASCAN_ACCEPT_LICENCE=true` (the app signs changes only for its own runner).

#### Upgrading from the old runner block

Before v1.9.0 this section had you add a `model-insightface` block to `compose.override.yaml`. Remove that whole block and run `docker compose up -d`: the service is in the compose file now. If the block stays, its `./models/insightface` folder replaces the runner's volume, the app has no key for the runner, and Settings > Models (and any face job) reports `runner_key_missing`; faces keep their boxes but get no InsightFace data until the block is gone. Your downloaded weights in `./models/insightface` are not reused: accept the licence once more in Settings > Models and the runner downloads them into its volume (you can delete the old folder afterwards). On arm64 (Raspberry Pi) the runner now starts with buffalo_s unless you choose a pack (or set `IMMASCAN_MODEL: insightface-buffalo_l` on the service to keep buffalo_l). The app follows such a change by itself, at its start or with the next face batch: it switches to the new pack and re-embeds every face crop once the pack is downloaded; no face is embedded under the old pack's name.

### Worker container

By default one container does everything. With the `worker` profile, a second container from the same image (`python -m immascan_api.worker`, no ports) runs the heavy jobs, so a job that runs out of memory or crashes there never takes the web UI down. It is worth it on a Raspberry Pi with 4 GB or more, or when you tag many faces. Add two lines to `.env` and run `docker compose up -d`:

```sh
COMPOSE_PROFILES=worker
IMMASCAN_DISPATCH=worker
```

- **Where jobs run.** Scans stay in the app container, which has the scanner (USB, `drivers` volume). Everything else runs in the worker: import, split and crop, photo processing and dust, faces, export, cleanup, place packs and map regions. The app keeps the job queue, the daily cleanup and the web UI. Both containers share `./data` and `./export`.
- **Same user.** If you set `user:` for `immascan`, set the same for `worker`, or the worker cannot open the database.
- **One host, local disk.** SQLite in WAL mode is safe for two processes on one machine's local disk, not on a network filesystem (NFS, SMB). Docker Desktop's file sharing on macOS and Windows has not been tested with two containers.
- **One worker.** Run a single `worker` container; `IMMASCAN_WORKERS` sets how many jobs it runs at once (default 1).
- **Health.** The worker touches `data/worker.heartbeat` every 10 s. When the heartbeat is older than a minute and jobs other than scans are waiting, the header says "worker not running", and Settings > Drivers & platform shows it too. A job held by a container that stopped beating goes back to the queue. A job whose process was killed (out of memory) fails as `worker_crashed` and can be retried from Jobs.
- **Updates.** Once the app has migrated the database to a newer version, an older worker finishes its running jobs and exits. `docker compose up -d` with the new image starts the matching one.
- **Memory on a Pi.** These are starting points only, not set by default and not yet measured on a Pi: `mem_limit: 1536m` on `immascan` and `mem_limit: 2g` on `worker`. Keep both above 1 GB, or set `IMMASCAN_LOW_MEMORY` to the same value on both: each container decides for itself whether [low-memory mode](#raspberry-pi) is on.

To go back to one container: run `docker compose rm -sf worker`, remove the two `.env` lines, then run `docker compose up -d`.

### Old CDs and DVDs

The Disc page reads data CDs and DVDs, home video DVDs and Video CDs included, into a disc image on the server and lists their files.

- **The drive.** A drive in the server, or a USB one connected to it, appears on the Disc page by itself. For a drive in another computer, install the small disc reader program there (Windows or Linux) and pair it with a code. Details, and what to do when the drive does not appear: [`deploy/README.md`](deploy/README.md).
- **Damaged discs.** Unreadable parts are skipped first and tried again in smaller steps at the end, which can take hours on a bad disc. Stop whenever you like: what was read stays on the server. "Try the damaged parts again" works later too, also in another drive, which often reads what the first one could not.
- **Photos and videos.** When the disc is read, they are compared with what is already in ImmaScan or was exported before, and only new ones are offered. Importing [photos](#photos-from-a-disc) and [videos](#videos-from-a-disc) is described below.
- **Files.** The file list marks every file as whole or partly recovered. Download single files, everything as a ZIP, or the image itself. A notice appears when parts of the disc's directory could not be read, because files may then be missing from the list.
- **Disk space.** An image takes the size of the disc (up to 700 MB for a CD, about 800 MB for a Video CD, whose image file looks twice as large because parts of it are empty, 8.5 GB for a DVD) until you delete the disc on the Disc page. Images are kept in `data/discs/`, so a backup of `./data` includes them. Imported videos need their size a second time until you delete the disc, and twice the largest one while it is looked through or exported.
- **Not yet.** Single recordings on discs from a DVD recorder in "VR mode" (the whole file comes in as one video), and the disc reader program for macOS. Copy-protected films and music CDs are not read.

#### Photos from a disc

- **Accept all** takes date, place and camera from the files and marks the photos Ready. Photos whose camera date looks wrong (a clock that was never set, a date in the future) wait in Review. The same button above the list of discs does it for every disc, each into an album with the disc's name.
- **Review one by one** changes nothing by itself: Review shows what the camera noted, to apply or dismiss.
- **The picture is not changed.** A disc photo has no split step, and it is exported as the file it was, in its own format, with your date, place, people and keywords added. Only when you correct its colours or dust is a new JPEG, TIFF or PNG made. BMP and GIF pictures are sent as PNG, because they cannot hold a date.
- **Exact copies** are skipped, also when you exported or deleted the photo before. Deleted ones can be brought back with a checkbox. The same picture saved in another size or quality is another file: it comes in and is shown as a possible duplicate.
- **Damaged photos** come in as far as they were recovered, marked "Partly recovered". When another try or another disc brings the whole file, it takes the damaged one's place, unless you exported the photo already; then it comes in as a new one.
- **Deleting the disc** keeps the imported photos and videos. The page says when you have exported or deleted all of them, so that the image can go, and how many other files on the disc (documents, music, formats ImmaScan does not know) go with it.

Limits:

- **Formats.** JPEG, PNG, TIFF, BMP and GIF. Animated GIFs are not imported.
- **Size.** Up to 128 megapixels; progressive JPEGs and interlaced PNGs up to 64, BMP and GIF up to 50. In low-memory mode up to 24, progressive JPEGs up to 8 (6 when the camera noted that it was turned) and GIF up to 16. Files with more than three colour values of 8 bits per pixel (CMYK, 16-bit) may have fewer. On a board with 512 MB, correcting a progressive JPEG close to that limit can use up the memory: the job fails and can be retried, or the app restarts and tries again.
- **TIFF.** One that holds its picture as a single large progressive JPEG (rare) may have about 35 megapixels, 10 in low-memory mode. Only the first page is shown.
- **Too large or not readable.** Such files stay on the disc's list with the reason and can be downloaded. What was too large in low-memory mode is tried again by the next import without it.
- **Changed dates, places and names.** When you change or remove the date or place of a disc photo, replace its caption, or leave names out of the export, no old copy of them may stay hidden in the file. Its metadata is then written anew: camera settings, copyright and keywords stay; the camera maker's private notes, small preview pictures, a second picture in the file and tags ImmaScan does not know are left out. A TIFF whose old tags cannot be removed is sent as a PNG.

#### Videos from a disc

- **What is taken.** The films of a home video DVD or a [Video CD](#video-cds), and the video files of a data disc: MP4, MOV, M4V, 3GP, AVI, MPEG, VOB, MTS and M2TS (AVCHD camcorders), MOD, TOD and TS (other camcorders), DV, DivX, WMV, ASF, MKV and WebM. The files of one DVD title become one video, so a camcorder DVD often gives a single long one. The menus of a DVD are left out.
- **Together with the photos.** "Accept all" and "Review one by one" take the videos too; untick **Also import the videos** to leave them out. Exact copies are skipped, and damaged videos come in as far as they were recovered, as for photos.
- **Photos first.** A long video is copied and looked through when nothing else is waiting, in steps, so you can scan and work on photos meanwhile. After the copy ImmaScan reads it once more and compares it with the disc.
- **In Review** you see ten pictures from the video and give it a date, a place, a description and names. The browser plays MP4 and MOV files with H.264 picture and AAC or MP3 sound; anything else can be downloaded.
- **Faces.** ImmaScan looks at one picture every two seconds and shows each person it finds once, with the time. Turn this on or off under Settings > General, **Look for faces in videos**; it is off by default in low-memory mode. In Review you can also start it for a single video. It takes long on a small computer: an estimated 3 to 9 minutes for an hour of video on a Pi 5, 11 to 31 minutes on a Pi 4, and much longer in low-memory mode.
- **What goes out.** An MP4, or a MOV where MP4 cannot hold the picture or the sound (DV, Motion JPEG, uncompressed sound). Picture and sound are the same data as on the disc: ImmaScan compares them before it sends the file. Date, place, description and names are written into it. WMV files, and those that cannot be packed anew safely, are sent as they are, with a small `.xmp` file next to them that holds the details. Trimming, turning, colours and dust are only for photos.

Limits:

- **Subtitles** of a DVD are not exported.
- **Dates, places and names you removed** are taken out of the file. Some camcorders (AVCHD, DV) also write the date and place into the picture itself, where ImmaScan cannot take them out. When it finds one that you removed, or a name in a file it cannot change, that video is held back, and the Export page asks you; it is sent only when you agree. It cannot see such a date in every file: not in HDV, and not in a DV recording that has it in a few places only. Camcorder files can also carry a recording time that ImmaScan does not show; it does not ask about that one.
- **Size.** Pictures up to 4K. In low-memory mode with about 320 MB, 4K video with 10-bit HEVC picture (newer phones and cameras) needs more memory than there is: such a video comes in and can be exported, but without its pictures and faces. Of one disc at most 5,000 video files are taken; the page says how many were left out.
- **Films it cannot open.** Some old formats (Flash video, RealVideo, Ogg, MXF) are not imported. They stay on the disc's page for download, and such a disc is never called finished.
- **Game CDs and other `.dat` files.** A `.dat` file can be a film copied from a Video CD, but many games and programs use that ending for anything. When ImmaScan cannot tell whether such a file is a film, it says so and never calls the disc finished, also when everything else on it is exported. Download the file and look; if it is no film, you can delete the disc yourself.

#### Video CDs

- **How they come in.** Put the disc in and read it like any other. ImmaScan reads the files first and then the films. Each film appears in the file list as `video-cd/track_02.mpg`, `track_03.mpg` and so on, and is imported like any other video.
- **Read by an older version.** Up to v1.31.0 the films were left out. The Disc page says so for such a disc: put it in again and choose **Read the films**. Everything read before stays as it is.
- **The disc reader on another computer** has to be updated too, and it does not do that by itself: install the new version there ([Windows](deploy/README.md#a-drive-on-a-windows-computer), [Linux](deploy/README.md#a-drive-on-a-linux-computer)). Until then the Disc page says that the reader needs an update, and the other files of the disc are read as before.
- **Faults in the picture are normal on old discs.** Films on a Video CD have less protection against scratches than files have, and a drive can return wrong data without noticing it. The film still comes in, with blocks or short jumps where data is wrong or missing. When ImmaScan finds such errors, it says so and never suggests deleting the disc, not even after the export. Watch the film first, then decide yourself. **Try the damaged parts again** reads only what is missing, not what came with wrong data.
- **What goes out.** A film without errors leaves as MP4, like other videos. One with read errors usually leaves as the `.mpg` it is, with an `.xmp` file next to it that holds date, place, description and names.
- **Times of faces** can be too early in a film with unread parts, by as much as is missing before them.
- **Not read:** the menus and still pictures that some Video CDs have.

### Offline places and maps

- **Place packs.** GeoNames packs for any country are downloaded under Settings > Places & maps, when you start them. After that, place search works offline.
- **Offline maps.** Regions are extracted from the Protomaps planet build under Settings > Places & maps, by country, a drawn area or coordinates.
- **Labels.** Offline maps show names (places, roads, water, points of interest), house numbers and route numbers in the app's language, drawn with your browser's own fonts (nothing extra is downloaded); town dots, shield shapes behind route numbers and one-way arrows are left out.

## Platform support

| | Linux amd64 | Linux arm64 (Pi 4/5) | macOS Docker Desktop | Windows Docker Desktop |
|---|---|---|---|---|
| File import | yes | yes | yes | yes |
| eSCL network scan, by address | yes | yes | yes | yes |
| eSCL network scan, mDNS discovery | yes (host network) | pending (host network) | no | no |
| USB scan (free SANE backends) | yes (`/dev/bus/usb`) | yes | no | no |
| Epson Scan 2 driver, from Epson's files (Settings > Drivers & platform) | yes (USB, Wi-Fi) | pending (built from Epson's source, USB only) | no | no |
| Face recognition runner (InsightFace, on by default) | yes (buffalo_l) | yes (buffalo_s; measured under qemu only) | yes | yes |

- **Images.** Both images (amd64 and arm64) pass `scripts/smoke.py` (import, split, ready, folder export). The arm64 run was under qemu on an amd64 host, not on a Pi.
- **Raspberry Pi.** Which board does what is [below](#raspberry-pi).
- **eSCL.** Verified on an Epson L3350: network scanning works up to 1200 dpi, as JPEG.
- **Epson L3350 over USB.** The free SANE backends do not support it (USB id 04b8:1407); Epson Scan 2 does. Verified with 6.7.94.0 on amd64: a 600 dpi full-bed scan gives an uncompressed 8-bit TIFF (5100 × 7020) in about 100 s over USB and 110 s over Wi-Fi.
- **Epson Scan 2 on arm64.** The driver builds from Epson's source in the `drivers` container (34 min under qemu) and lists the L3350 over USB. A scan under qemu crashed inside the emulated USB transfer, so arm64 scanning still needs a check on a real Pi.
- **Face recognition runner.** The `immascan-model` image is about 480 MB on amd64 and 490 MB on arm64 (Python, onnxruntime, NumPy, Pillow; no weights). Idle without weights it uses about 50 MB of RAM on amd64 (measured with `docker stats`). On arm64 it was measured only under qemu on an amd64 host: about 110 MB, which includes the emulator's own overhead, so a Pi should need less; it starts with buffalo_s and waits for the licence there too. Loading and embedding with real weights on a Pi has not been measured yet.
- **In the app.** Settings > Drivers & platform shows the same matrix, plus what your install detects.

### Raspberry Pi

These come from simulations on an amd64 PC (memory caps, estimated speed), not from real boards.

| Board | What to expect |
|---|---|
| Pi 5 | Everything. The more accurate orientation model (v2) is picked only on processors of this class. |
| Pi 4, 2 GB or more | Everything, with orientation model v1. |
| Pi 3B+, 1 GB | Low-memory mode, with more room than a Zero 2 W. Turn the face recognition runner off. |
| Zero 2 W, 512 MB | Low-memory mode, with the limits below and little memory to spare. |

**Low-memory mode** turns itself on when the app may use 1024 MB or less (the machine's memory or the container's limit, whichever is lower) and changes this:

- Orientation uses v1, without the test at the first start. Printed dates are read only if you turn that on in Settings (it fits a Zero 2 W).
- Larger dust and scratch defects are filled with the simple method: one MI-GAN run needs about 350 MB on its own.
- Faces and dust are searched on a smaller copy of the photo.
- Faces in videos are not looked for unless you turn that on in Settings.
- Jobs run one by one, and logging in waits for the running one, 50 seconds at most (checking the password takes 64 MB, and that is not lowered).
- Colour previews and face boxes you draw in Review wait for the running job too. After 10 seconds the server answers "busy": the colour preview asks again by itself, a face box you moved stays on the screen and you save it again, and a new one has to be drawn again.

**On a Zero 2 W:**

- Use the 64-bit Raspberry Pi OS Lite. In a simulation with 320 MB for the container and no swap, 54 jobs (nine A4 pages at 300 dpi with 18 photos, logging in meanwhile) ran without running out of memory; the most in use was about 270 MB, and about 300 MB when colours and face boxes were changed in Review while photos rendered. In a harder test (constant changes in Review during eight page imports) one photo render ran out of memory; the app went on, and such a job can be started again on the Jobs page. A disc with 200 photos of 8 megapixels was imported and analysed with at most 290 MB in use; the one job that ran out of memory there, on one of the two largest photos, went through at the second try, which it makes on its own. The margin is thin, so keep other programs off the board. Swap or zram on the host gives more room; that is your system's setting, not ImmaScan's.
- Videos: in the same simulation a disc with a one-hour DVD title of 1 GB and five photos was read, imported, searched for faces and exported without running out of memory; the most in use was about 265 MB. These are times of a desktop PC, busy with other work: the face search took 13 minutes, and a page scanned meanwhile waited up to 35 seconds, or a minute and a half while the video was exported. The board is much slower: expect hours for the faces and minutes for such a page.
- Scan at 300 dpi. One A4 page at 600 dpi fitted in the simulation, with less room to spare.
- Be patient: splitting a page was estimated at 4 to 9 seconds, and low-memory mode itself, which trades speed for memory, was not timed.
- Set `IMMASCAN_FACE_RUNNER=0` in `.env`, and do not use the `worker` container.
- The board has one USB data port. A USB scanner needs an OTG adapter, and with anything else on the port a powered hub. A network scanner needs neither.

## Privacy and security

**Local-first.** Everything stays on your hardware and there is no telemetry. The models in the image run on the CPU, locally.

**What goes online, and when:**

| What | When | Where |
|---|---|---|
| Map tiles | When a map is shown. On by default; switch off under Settings > Places & maps, ideally after downloading an offline region. | OpenFreeMap |
| Place search | Only if you turn it on (off by default), when you press Enter, "Search online", or click the map outside an installed pack. Only the search text or clicked coordinates are sent, one request per second at most. | The Nominatim server you set |
| Place packs | When you start a download | GeoNames |
| Offline map regions | When you start a download | Protomaps builds |
| InsightFace weights | Only in the optional runner, after you accept the licence | Hugging Face |
| Image updates | When you or the updater pull | GHCR |
| Exports | When you export | The targets you configured |

The `drivers` container runs with no network at all; you download Epson's files yourself.

**Security model.**

- **Single user, LAN only, plain HTTP** (HTTPS with the [reverse proxy example](#reverse-proxy-with-tls)). Set the password right after the first start.
- **Encrypted secrets.** Export-target passwords and keys are encrypted at rest with `data/secret.key` and are never sent back to the browser.
- **Address checks.** Scanner addresses must be on your local network. Export targets refuse loopback, link-local and cloud-metadata destinations.
- **Hardened containers.** They run read-only, as a non-root user, with all capabilities dropped and `no-new-privileges`.

**Face data.** Face recognition produces biometric data of identifiable people, often relatives who did not agree to it. For a private family archive on your own hardware, the household exemption applies (GDPR Art. 2(2)(c), KVKK Art. 28(1)(a)). If you run ImmaScan for others (a studio, an association), you are the controller and must get consent yourself. Erasure is built in:

- Deleting a person removes their samples, crops and embeddings.
- Settings has "Delete all face data". A partly recovered disc photo that a better copy completes later is searched for faces again, like a newly imported one.
- Cleanup after export removes unnamed faces with their photo.
- The export option "Leave out face regions and person names" keeps names out of the files.

This describes the software and is not legal advice.

## Updating

Images are published to GHCR for amd64 and arm64. `:latest` is the release last promoted to `main`; see [`.env`](#env) for the other tags.

### Install with the updater

`deploy/immascan-update.sh` installs and updates. From a clone of the repo:

```sh
sudo mkdir -p /data/immascan && sudo chown "$USER" /data/immascan   # any dir works: set IMMASCAN_DIR for it
cd /data/immascan && mkdir data export
cp /path/to/immascan/deploy/immascan-update.sh .
cat > compose.override.yaml <<'YAML'
services:
  immascan:
    user: "1000:1000"   # your uid:gid, so ./data and ./export need no chown
  ripper: {user: "1000:1000"}   # the same: the disc reader reads a key the app writes
YAML
echo IMMASCAN_TAG=latest > .env
./immascan-update.sh        # pulls the image and writes compose.yaml
docker compose up -d        # first install only: nothing was running, so start it yourself
```

### What the updater does

`immascan-update.sh [--no-start]` runs these steps:

1. `docker compose pull`
2. Copy `/app/deploy/compose.yaml` out of the image it just pulled.
3. Check it with `docker compose config` together with your override.
4. Keep the old one as `compose.yaml.prev` and move the new one into place.
5. `docker compose up -d`

If any step fails, it exits non-zero and the current `compose.yaml` stays. If no ImmaScan container is running because you stopped it on purpose, files and images are still updated but nothing is started.

Things it does not do:

- **Prune old images.** Run `docker image prune -f` now and then.
- **Update itself.** The script is a copy and does not change with the image; copy it again from the repo when you upgrade.

**Rolling back.** Run `mv compose.yaml.prev compose.yaml`, set `IMMASCAN_TAG` to the old version, then run `docker compose up -d`.

### Daily updates

Run the updater daily as a systemd **user** timer. The unit assumes `/data/immascan`; for another directory, edit `ExecStart` and add `Environment=IMMASCAN_DIR=...`.

```sh
mkdir -p ~/.config/systemd/user && cp /path/to/immascan/deploy/systemd/immascan-update.* ~/.config/systemd/user/
loginctl enable-linger "$USER"      # runs without a login session
systemctl --user daemon-reload && systemctl --user enable --now immascan-update.timer
journalctl --user -u immascan-update    # what it did
```

To stop updates: `systemctl --user disable --now immascan-update.timer`. `docker compose stop` stops ImmaScan itself; the updater then still updates files and images but does not start it.

## Troubleshooting

- **"Scanner not found".** A USB scanner plugged into another port gets a new device name. In Settings > Scanners, press "Find it again" or pick its device from the list.
- **No USB scanner detected.**
  - Check Settings > Drivers & platform: the USB bus must be visible.
  - The container needs the USB bus as a volume, `device_cgroup_rules: ["c 189:* rmw"]` and a `group_add` with the gid that owns `/dev/bus/usb/*/*` (see [USB scanners](#usb-scanners-sane)).
  - Docker Desktop cannot pass USB through.
  - The free SANE backends do not support every scanner; some Epson models need [Epson Scan 2](#epson-scan-2).
- **"Self-signed certificate" prompt.** This is normal for network scanners. Choose "Trust and add" to trust the certificate for that scanner only.
- **Epson driver uploaded, scanner missing.**
  - The `drivers` service prepares it within seconds; if Settings > Drivers & platform says it has not picked up the change, run `docker compose up -d` (the service is not running). The app needs no restart.
  - Settings > Drivers & platform shows whether the driver is prepared and, if preparation failed, the end of its log and "Retry preparation".
  - A Wi-Fi scanner also needs its IP address on that page.
- **Prints merged or missed.** Fix the boxes in Split, or rescan with a dark sheet and gaps.
- **Photo upside down.** Rotate it in Review. The automatic guess comes from the faces found and an orientation model, and both can be wrong. Settings > Orientation model shows which model turns new photos (v1 fast, v2 more often right), what the benchmark measured on your machine, and lets you choose; a change applies to photos cut afterwards, not to those already cut. To help judge the models on your own scans, turn on **Settings > General, Debug, Log orientation guesses** (off by default): each newly cut photo then writes one line of numbers (both models' scores per quarter turn, the chosen turn, unsure, faces per turn, times, sizes, dpi, scanner or import; no pictures, no names), and the line later notes whether you kept the guess (marked ready or exported unturned) or turned the photo, and to what. Cuts take longer while it is on (both models run). The block shows the counts, downloads the log as CSV or JSON, and clears it; turning it off or deleting a photo keeps the lines. The same switch also logs each printed-date read (the border text read, the date hint, and whether you applied it, set another date, dismissed it or left it alone); that log keeps the text read from borders, which can include names, and has its own CSV/JSON download.
- **Export failed.** Jobs and the Export progress list show the reason (target unreachable, wrong password, folder not writable, ...). Fix it and press "Retry failed".
- **"The export folder is not mounted."** The compose file has no `./export:/export` volume (on `immascan`, and on `worker` if you use it). Add it and restart.
- **"Cannot write to the target folder."** `./export` must be writable by the container user (uid 10001, or the `user:` in `compose.override.yaml`). If Docker created it as root, run `sudo chown 10001:10001 export`.
- **"Worker not running".** See [Worker container](#worker-container). Check `docker compose ps` and that `worker` has the same `user:` as `immascan`.

## Known limits

- SMB, FTPS and Immich export have not been tested against real servers. Folder and SFTP are covered by tests.
- The arm64 image has run under qemu only, never on a Raspberry Pi, so Pi speed and memory are simulated ([Raspberry Pi](#raspberry-pi)).
- Orientation can be unsure on photos without clear faces; those are marked "orientation unsure".
- Network scanners are found by mDNS only with the host network on Linux, and only when the scanner answers with its address and port in one reply; otherwise add them by address.

## Development

- **Dev server.** `docker compose -f compose.dev.yaml up -d --build` builds the images from your working tree and runs them as project `immascan-dev` on port 8480, with data under `${IMMASCAN_DEV_DIR:-/data/immascan-dev}` and the model runner included. See the header of that file. `deploy/compose.yaml` is production and is never edited for development.
- **Stack.** Python with uv (FastAPI, SQLAlchemy, SQLite WAL, pyvips, OpenCV, onnxruntime) and a Next.js static export built with Bun. The components are `apps/api`, `apps/web` and `apps/model-runner`; each has its own `CLAUDE.md`.
- **Gate.** The checks every change must pass are listed in [`CLAUDE.md`](CLAUDE.md) under Workflow: ruff, mypy, pytest, the web lint, typecheck and tests, the fixture check and the leak scan.
- **End-to-end tests.** In `apps/web`, run `bun run build && bun run e2e` (Playwright with axe). They need uv, Chrome and exiftool; see `apps/web/CLAUDE.md`.
- **Smoke test.** `scripts/smoke.py IMAGE [platform]` drives a built image through import, split and export.
- **Model weights.** `scripts/dev_models.sh` fetches the pinned weights for local runs.
- **FFmpeg.** `scripts/dev_ffmpeg.sh` builds our ffmpeg for the video tests (needs Docker), or copies it out of an image of the same version.
- **Decisions.** Recorded in [`docs/DECISIONS.md`](docs/DECISIONS.md); the roadmap is in [`BACKLOG.md`](BACKLOG.md), and releases are listed in [`CHANGELOG.md`](CHANGELOG.md).

## Contributing

Contributions are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for the rules:

- **Agreement.** By contributing you agree to its contributor licence agreement.
- **Sign-off.** Every commit needs a `Signed-off-by` line (`git commit -s`).
- **Commits.** Use Conventional Commits, and run the gate before opening a pull request.
- **Test images.** They must be synthetic or public domain, with a source line in `SOURCES.md`. Never commit real personal photos.

## Licence

ImmaScan is source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE.md): non-commercial use only. It is not open source.

### Third-party models

| Model | Job | Licence | Where |
|---|---|---|---|
| YuNet | face detection, orientation vote | MIT | in the image ([licence and source](apps/api/src/immascan_api/weights/SOURCES.md)) |
| SFace | face recognition | Apache-2.0 | in the image (fetched at build, sha256-pinned) |
| MI-GAN | filling larger dust and scratch defects | MIT (weights); trained on Places2, whose terms are research-oriented | in the image (fetched at build, sha256-pinned) |
| DINOv2 ViT-S/14 with registers (8-bit ONNX) | near-duplicate detection | Apache-2.0 | in the image (fetched at build, sha256-pinned) |
| PP-OCRv3 English detection + recognition (PaddleOCR, RapidOCR's ONNX export) | dates printed on the print's border | Apache-2.0 | in the image (fetched at build, sha256-pinned) |
| orientation-v1 (our own) | orientation of photos without clear faces (the fast one; Settings > Orientation model) | PolyForm Noncommercial 1.0.0; start weights BSD-3-Clause (torchvision); trained on CC BY 2.0 Open Images photos, each author credited in the `images.csv.gz` asset of the [`orientation-v1` release](https://github.com/birkanozer/immascan/releases/tag/orientation-v1) | fetched at build from that release ([model card](models/orientation/MODEL_CARD.md)) |
| orientation-v2 (our own) | orientation of photos without clear faces (more often right, ~0.4-1.3 s per photo on a PC; used when the benchmark measures it under 1 s, or when chosen in Settings) | PolyForm Noncommercial 1.0.0; a head on the DINOv2 model above (Apache-2.0); trained on the same CC BY 2.0 photos as v1, each author credited in the `images.csv.gz` asset of the [`orientation-v1` release](https://github.com/birkanozer/immascan/releases/tag/orientation-v1) | fetched at build from the [`orientation-v2` release](https://github.com/birkanozer/immascan/releases/tag/orientation-v2) ([model card](models/orientation/MODEL_CARD.md)) |
| InsightFace buffalo_l, buffalo_s | more accurate recognition | non-commercial | never in an image: the face recognition runner downloads them into its volume after you accept the licence in Settings |

Licence texts ship next to the weights in the image. No model weights are downloaded at run time unless you accept InsightFace's licence for the face recognition runner. Exiftool and SANE (`scanimage`) are used as separate programs, never linked.

### FFmpeg

The app image has its own small build of [FFmpeg](https://ffmpeg.org) (`ffmpeg` and `ffprobe`, unchanged, under the LGPL 2.1 or later), which ImmaScan runs as separate programs. It is built without GPL parts and without network code. The licence text and the build options are next to it in `/app/bin`; the source code and the build script are attached to each [release](https://github.com/birkanozer/immascan/releases) that contains it. FFmpeg is based in part on the work of the Independent JPEG Group.
