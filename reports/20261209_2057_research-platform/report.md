# ImmaScan platform research (fetched 2026-12-09)

Legend: [V] verified from the cited source this session; [I] my inference / general knowledge, not verified by a source; [?] could not be determined.
Epson pages (support.epson.net) and the AUR returned 403 / bot-wall to automated fetches, so Epson claims below come from secondary sources (nixpkgs, FreeBSD ports, Flathub, Epson's PDF manual, search snippets).

---------------------------------------------------------------------
## 1. SANE scanning from a container

### 1a. sane-airscan (eSCL/WSD) in a container

**mDNS discovery with network_mode: host on Linux: YES [I, standard behaviour] with caveat.**
- sane-airscan discovers via DNS-SD (needs Avahi) and WS-Discovery. Network names require Avahi: "For filtering by network name to work, Avahi must be running" (sane-airscan.5.md).
  https://raw.githubusercontent.com/alexpevzner/sane-airscan/master/sane-airscan.5.md
- Caveat [I]: in a container you must run avahi-daemon inside the container (or mount the host's /run/avahi-daemon/socket and use the host's Avahi + dbus). With host networking, a second Avahi in the container competes with the host's one (port 5353). Best practice: bind-mount host avahi socket, or skip discovery (see below).
  Related: https://github.com/librespot-org/librespot/wiki/librespot%2C-mDNS%2C-networking-and-containers (competing mDNS stacks; bridge networking blocks mDNS)
- Bridge networking: mDNS multicast does not cross the bridge [V via librespot wiki]. WSD discovery is also multicast.

**Docker Desktop Mac/Windows host networking: NOT usable for LAN discovery. Caveat/NO.**
- Host networking exists in Docker Desktop >= 4.34 but is opt-in (Settings > Resources > Network > Enable host networking) [V]. It works at layer 4 only: "TCP and UDP supported", containers cannot bind host IPs because they have no direct access to the host's interfaces, Linux containers only, not with Enhanced Container Isolation [V]. It maps container<->host `localhost`; it does not put the container on the Mac's LAN. Multicast/mDNS is not mentioned anywhere in the docs [V: absent]; since the container still lives in the Linux VM, multicast to the physical LAN will not reach it [I]. Community reports agree discovery protocols fail on Docker Desktop for Mac.
  https://docs.docker.com/engine/network/drivers/host/
  https://forums.docker.com/t/multicast-not-working-even-with-net-host/134035
  https://forums.docker.com/t/does-docker-work-with-mdns/137508
- OrbStack: supports `--net=host` (reachable on the Mac's localhost) [V]; docs do not say anything about multicast/mDNS from containers [?].
  https://docs.orbstack.dev/docker/network
- Colima / Podman machine: also VM based, same limitation [I].
- Windows Docker Desktop: same VM architecture [I]; (WSL2 mirrored mode not investigated).
- WORKS everywhere: outbound unicast. A container in default bridge mode can reach a LAN scanner by IP via NAT (eSCL is plain HTTP(S) on 80/443/8080). So manual URL config is the portable path [I, standard NAT behaviour].

**Manual scanner URL in airscan.conf without discovery: YES [V].**
From the upstream airscan.conf:
```
[devices]
"Kyocera MFP Scanner" = http://192.168.1.102:9095/eSCL      ; eSCL (default protocol)  leak-scan: allow
name2 = url2, protocol          ; protocol can be escl or wsd
name2 = disable
[options]
discovery = disable   ; disables both DNS-SD and WS-Discovery
ws-discovery = off    ; disables only WSD discovery
```
- Env var `SANE_AIRSCAN_DEVICE` "overrides all devices, manually configured in the config files and disables auto discovery" (man page).
- `airscan-discover` utility helps find the URL.
  https://raw.githubusercontent.com/alexpevzner/sane-airscan/master/airscan.conf
  https://manpages.debian.org/man/sane-airscan
- Formats: backend handles color and grayscale; JPEG/PNG/TIFF/BMP decoders in the source; PDF is not decoded [V partly: README]. https://github.com/alexpevzner/sane-airscan
- Also: python could bypass SANE entirely and speak eSCL (plain HTTP/XML) itself [I] - removes SANE+Avahi from the image and works on Mac/Windows Docker Desktop.

### 1b. USB scanners

**Linux: YES [I, standard Docker behaviour].** Options: `devices: ["/dev/bus/usb:/dev/bus/usb"]` (+ `group_add` for the `plugdev`/scanner gid, or `privileged: true`), libusb inside the image; host udev rules decide device-node permissions (container has no udev; hotplug of a re-enumerated device changes the node, so bind the whole /dev/bus/usb dir, and optionally `device_cgroup_rules: ['c 189:* rmw']`). Gotcha: host `ipp-usb` daemon (IPP-over-USB MFPs) or host `saned`/`epsonscan2` can claim the interface -> "device busy" [I; Linux Mint forum thread says ipp-usb can interfere with Epson driver: https://forums.linuxmint.com/viewtopic.php?t=395645]. Rootless Podman needs host udev rule/group mapping (`--group-add keep-groups`) [I].

**Docker Desktop Mac/Windows: no direct passthrough; USB/IP is the only official route and is clumsy.**
- Docker FAQ: Docker Desktop does not support direct USB passthrough; USB over IP can forward devices into the Docker Desktop VM. https://docs.docker.com/desktop/faqs/ , https://docs.docker.com/desktop/features/usbip/
- Doc procedure [V]: run a USB/IP server on the host (example: jiegec/usbip, Rust), run a **privileged** `--pid=host` container, `nsenter -t 1 -m`, `usbip attach -r host.docker.internal ...`, then `--device` into the actual container; the attaching container must stay running; "Docker can't guarantee every possible USB device works". Doc example uses an emulated HID keyboard, not a real scanner. Verdict: not realistic for end users; scanners (libusb bulk transfers, vendor firmware upload) untested.
  https://blog.golioth.io/usb-docker-windows-macos/
- OrbStack USB page exists but content not retrievable [?].
- Recommendation: on Mac/Windows support network scanners (eSCL) and/or folder import only.

### 1c. Epson epsonscan2 on Linux

**Licence: split, partly non-free [V].**
- Epson's 2024 manual: core package LGPL-2.1+; the plug-in package is under the SEIKO EPSON SOFTWARE LICENSE AGREEMENT; binary files shipped inside the sources are also under the Epson EULA. An older (2019) manual lists GPLv3 + LGPL. AUR metadata: `GPL-3.0-or-later, LicenseRef-EULA`; nixpkgs: `lgpl21Plus` without plugins, `unfree` with `withNonFreePlugins`. Flathub: "Special License ... scanner drivers contain Proprietary components".
  https://download3.ebz.epson.net/dsc/f/03/00/12/70/23/9e606ff7ca683b6f1487d404e724f0639c9599ea/epsonscan2_man_e.pdf (binary PDF; text got via pdftotext of the 2019 copy)
  https://tangled.org/tjh.dev/nixpkgs/blob/python-updates/pkgs/by-name/ep/epsonscan2/package.nix (via search result)
  https://flathub.org/apps/net.epson.epsonscan2
  https://aur.archlinux.org/packages/epsonscan2-non-free-plugin (listed LicenseRef-EULA)
- **Network scanning requires the non-free plugin** (`epsonscan2-non-free-plugin`, es2netif/es2intif binaries); the plug-in also supplies some USB support for older models. "Installing plug-in package (When network scanning or optional image processing function is required)". Network devices are added via the GUI "Add Network Scanner", by editing `~/.epsonscan2/Network/epsonscan2.conf` ([Network] section with IPs) or `--set-ip`. https://download.ebz.epson.net/man/linux/epsonscan2_e.html (Epson manual); FreeBSD note https://github.com/freebsd/freebsd-ports/blob/main/graphics/epsonscan2/files/Read_me.FreeBSD.in
- **Redistribution: do NOT bundle the plugin in a public image [I, strong].** It is under Epson's EULA, I could not retrieve its redistribution clause (Epson site 403) [?]; nixpkgs/AUR/Arch all mark it unfree and make the user fetch the Epson download themselves. Safe design: the image contains only the LGPL core at most, and a documented opt-in `INSTALL_EPSONSCAN2_PLUGIN=1` build arg / first-start downloader where the user accepts Epson's EULA. Check the EULA text yourself before any bundling.
- **Architectures: x86_64 (and 32-bit armv7l .deb for Raspbian) only; NO official aarch64 [V-ish].** Epson's page offers a deb for ARM only for Ubuntu MATE and armv7l for Raspbian; AUR bundles are armv7l + x86_64; nixpkgs restricts to x86_64-linux (i686 dropped 2025); Flathub lists only x86_64. The core is available as source (`epsonscan2-<ver>.src.tar.gz`, cmake build) so an arm64 source build of the core may be possible [I], but the **plugin is binary-only for x86_64/armv7l**, so network scanning on arm64 is a blocker (workaround: run the x86_64 image under qemu/Rosetta, or armhf libs on a 64-bit Pi OS via multiarch [I, untested]).
  https://support.epson.com.cn/linux/en/epsonscan2.php (via search snippet; direct fetch 403)
  https://aur.archlinux.org/packages/epsonscan2-bin
- **Installable in Debian-based container: yes for amd64 [I]** (debs from Epson via download; needs libs: Qt5, libusb, boost, libpng etc. per package deps).
- **SANE backend: yes, `libsane-epsonscan2.so` exists [V]** ("does work, but requires some manual configuration": add `epsonscan2` to dll.conf; network scanners need a hint file with IPv4 addresses). https://github.com/freebsd/freebsd-ports/blob/main/graphics/epsonscan2/files/Read_me.FreeBSD.in
- **EcoTank L3350 support: UNKNOWN [?].** No source lists L3350 (or L3250) in the epsonscan2 supported-model list; Epson's Linux support is model-dependent and unsupported officially (https://www.epson.eu/en_EU/faq/KA-01487). VueScan claims L3350 support (https://www.hamrick.com/vuescan/epson_l3350.html) - a commercial third-party claim. **Test with the real device (`es2netif`/epsonscan2 --list) before designing around it.**

### 1d. Epson EcoTank L3350 via eSCL

- **No direct information on L3350 eSCL exists [?].** Epson markets it as "Wi-Fi & AirPrint" (https://www.epson.eu/en_EU/products/printers/inkjet/consumer/ecotank-l3350-a4-multifunction-wi-fi-%26amp%3B-airprint-ink-tank-printer-with-up-to-3-years-of-ink-included/p/53755); AirPrint certification covers printing, not necessarily scanning (eSCL).
- **Surprise / risk:** its closest sibling, the L3250, is listed in sane-airscan's compatibility table as **eSCL: No, WSD: Yes**, and "WSD scanning on the L3250 is disabled by default and must be enabled in the Embedded Web Server" (note 12). https://github.com/alexpevzner/sane-airscan/wiki/Scanners
  If L3350 behaves alike (plausible, same platform [I]) you get WSD only.
- **WSD resolution cap:** on the Epson ET-2710 (WSD only) sane-airscan offered only `--resolution 100|300dpi` despite the 1200+ dpi hardware spec; maintainers: "airscan cannot do anything about this; it can only work with what it is told by the device", and eSCL "would have offered a wider range". https://lists.debian.org/debian-user/2022/05/msg00129.html
- eSCL itself: resolution list comes from the scanner's /eSCL/ScannerCapabilities XML (supported discrete resolutions or range), sane-airscan merely exposes them; formats advertised are typically image/jpeg (and often application/pdf, sometimes png); sane-airscan decodes JPEG/PNG/TIFF/BMP, not PDF [I + README]. No source documents Epson capping eSCL below the optical resolution; one of the sane-airscan notes shows other vendors silently downscaling (Lexmark CX317dn 600->400 dpi) [V].
- Action: on the user's L3350 run `curl http://<ip>/eSCL/ScannerCapabilities` (and `airscan-discover`, `scanimage -A -d airscan:...`) to see eSCL vs WSD and the max dpi. If only WSD/300 dpi appears, high-res (600-1200 dpi photo scanning) needs epsonscan2 (x86_64 only, plugin non-free) or the Epson web scanner flow.
- Epson Scan 2 itself: device supports USB; epsonscan2 over network goes via plugin.

---------------------------------------------------------------------
## 2. Face models

| Model | Licence | Notes / source |
|---|---|---|
| OpenCV Zoo YuNet (face_detection_yunet_2023mar*.onnx, new 2026may dynamic-shape) | **MIT** [V] | "All files in this directory are licensed under MIT License." https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet ; trained via ShiqiYu/libfacedetection.train (training data WIDER FACE [I]) |
| OpenCV Zoo SFace (face_recognition_sface_2021dec*.onnx; MobileFaceNet + SFace loss) | **Apache-2.0** [V] | https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface ; page does not name the training set (paper: MS1M-type data [I]; MS-Celeb-1M was withdrawn by Microsoft, so "clean licence" is about code/weights, not data provenance) |
| InsightFace buffalo_l / antelopev2 / buffalo_s etc. | **Non-commercial research only** [V] | InsightFace README: code MIT but "the training data and the models trained on it ... available for non-commercial research purposes only"; model zoo README: "ALL models are available for non-commercial research purposes only". Commercial contact for the OSS recognition pack: recognition-oss-pack@insightface.ai. https://github.com/deepinsight/insightface , https://github.com/deepinsight/insightface/tree/master/model_zoo |

- **Immich** hosts re-exported ONNX copies on Hugging Face (`immich-app/buffalo_l`, `immich-app/antelopev2`, tagged licence "other: insightface", card just points to the InsightFace licence section; no licence text of its own). The ML container **downloads models on first use** (checks cache, downloads if missing) into `MACHINE_LEARNING_CACHE_FOLDER` (default `/cache`, a volume); `MACHINE_LEARNING_PRELOAD__*` can pre-fetch. Models are not baked into the image. This is the pattern to copy: never ship InsightFace weights in your image; download at runtime from the user's machine, show the licence notice, make the model selectable. 
  https://huggingface.co/immich-app/buffalo_l , https://huggingface.co/immich-app/antelopev2 , https://docs.immich.app/features/facial-recognition/ , https://docs.immich.app/install/environment-variables/
  (Immich is AGPL; it does not claim the weights are open.)
- **Permissive alternatives**
  - YuNet (MIT) for detection + SFace (Apache-2.0) for embeddings = cleanest licence pair, small, CPU-fast on a Pi; SFace accuracy (LFW ~99.4% per OpenCV zoo benchmarks [I]) is below ArcFace-R50/buffalo_l (w600k_r50) on hard cases.
  - dlib `dlib_face_recognition_resnet_model_v1`: dlib-models repo says released to public domain (CC0 mirror listing); ~99.38% LFW; 128-d; needs conversion from dlib format (community dlib->ONNX converters exist, licence unverified). https://github.com/davisking/dlib-models
  - EdgeFace (Idiap): HF card says **CC BY-NC-SA 4.0** (non-commercial); a third-party mirror claims BSD-3 - unverified, treat as NC. https://huggingface.co/idiap/EdgeFace-Base
  - AdaFace, FaceNet (VGGFace2/CASIA weights): code MIT but weights trained on scraped datasets with research-only terms [I, not verified this session].
  - Note: "permissive licence on weights" never cleans dataset terms (MS1M, VGGFace2, WebFace); for a self-hosted open-source app where the user downloads the weights, risk is low; for bundled public images use YuNet+SFace.

---------------------------------------------------------------------
## 3. GeoNames / geocoding

Sizes via HTTP HEAD on https://download.geonames.org/export/dump/ (2026-12-09):
| File | Compressed size |
|---|---|
| allCountries.zip | 422,596,122 B (~403 MiB / 423 MB) |
| cities500.zip | 13,954,230 B (~13.3 MiB) |
| cities1000.zip | 11,116,758 B (~10.6 MiB) |
| cities5000.zip | 5,736,315 B (~5.5 MiB) |
| cities15000.zip | 3,370,747 B (~3.2 MiB) |
| TR.zip | 3,701,629 B (~3.5 MiB) |
| DE.zip / US.zip | 7.5 MB / 71 MB |
| admin1CodesASCII.txt | 151 KB |
| zip/allCountries.zip (postal codes) | 20 MB |
(All Last-Modified 2026-12-09 02:4x GMT.)
- **Update cadence: daily** extract; also daily `modifications-<date>.txt` / `deletes-<date>.txt` files for sync. https://download.geonames.org/export/dump/readme.txt , https://www.geonames.org/export/
- **Licence: Creative Commons Attribution 4.0** [V: "This work is licensed under a Creative Commons Attribution 4.0 License" in readme.txt and site footer]. Attribution: "give credit to GeoNames when using data or web services with a link or another reference to GeoNames"; data "as is" without warranty. https://creativecommons.org/licenses/by/4.0/
- Reverse geocoding offline from cities500/1000: nearest populated place (kd-tree/BallTree on lat/lon; admin1 names from admin1CodesASCII + countryInfo). Ship none in the image, download at first run (or ship cities1000 ~11 MB, licence permits redistribution with attribution) [I].
- **Nominatim public API policy** https://operations.osmfoundation.org/policies/nominatim/ [V]: max 1 req/s absolute; scripts running >1 day or at regular intervals: 4 req/min; must send a valid HTTP Referer or an identifying User-Agent (stock library UAs not acceptable); results must be cached; clear attribution; bulk geocoding not encouraged (one-off: single thread, one machine); systematic queries incl. "reverse queries in a grid" prohibited; limits apply to total traffic of all of an app's users; "heavy use" definition may change. => For a self-hosted per-user app that reverse-geocodes a few hundred photos manually it is tolerable only if opt-in, throttled to 1/s, cached, with a distinct UA; default should be offline GeoNames.
- **Photon** (komoot) Apache-2.0; public demo server at photon.komoot.io only OK for "very occasional searches", otherwise self-host; reverse geocoding supported; self-hosting planet ~95 GB disk (2026), 64 GB RAM recommended, Java 21+, GraphHopper publishes weekly dumps for world and selected countries. Not realistic on a Pi; fine as an optional URL setting. https://github.com/komoot/photon

---------------------------------------------------------------------
## 4. Maps

- **Protomaps planet PMTiles**: daily builds at `https://build.protomaps.com/YYYYMMDD.pmtiles`; 20261208 build = **140,234,948,126 B (~140 GB / 130.6 GiB)** per HEAD. Docs say "roughly 120 GB, zoom 0-15" (outdated), maxzoom 15, daily builds list at maps.protomaps.com/builds; "URLs may change", don't hotlink in products. https://docs.protomaps.com/basemaps/downloads
- **`pmtiles extract`** (go-pmtiles CLI v1.31.2 current): `pmtiles extract SRC.pmtiles OUT.pmtiles --bbox=minlon,minlat,maxlon,maxlat` or `--region=country.geojson` (Polygon/MultiPolygon/Feature(Collection)); `--maxzoom`, `--minzoom`, `--download-threads`, `--overfetch`, `--dry-run`; SRC may be a remote URL (uses HTTP range requests), must be clustered; each extra zoom level roughly doubles size. https://docs.protomaps.com/pmtiles/cli
- **Typical sizes**: I could not obtain per-country figures (running the CLI against the remote planet was blocked by the sandbox; no published table found) [?]. Anchors: Berlin-area bbox at full zoom = 84 MB; whole world to z5 = 17 MB (pyviz tutorial / Simon Willison TIL). Rough estimate [I, unverified]: small country (NL/CH) ~1-3 GB at z15, Germany/France/Turkey ~4-8 GB at z15, much less at --maxzoom=12-13. Tell users to run `--dry-run` first; offer a country picker with maxzoom ~13 default.
  https://pyviz-tutorial.readthedocs.io/en/latest/protomaps/extract.html , https://til.simonwillison.net/gis/pmtiles
- **Licence**: the basemap is an ODbL "Produced Work"; OpenStreetMap attribution ("© OpenStreetMap contributors") required. https://docs.protomaps.com/basemaps/downloads . (Tileset build code BSD-3 / style package MIT [I]).
- **MapLibre + PMTiles offline**: `import {Protocol} from 'pmtiles'; maplibregl.addProtocol('pmtiles', new Protocol().tile)`, source url `pmtiles://https://host/file.pmtiles` (or a same-origin relative URL); the server must support HTTP Range requests (FastAPI StaticFiles / Starlette FileResponse supports ranges in recent versions; nginx does). https://maplibre.org/maplibre-gl-js/docs/examples/pmtiles-source-and-protocol/
- **Fonts/sprites self-hosting**: `protomaps/basemaps-assets` repo gives glyph PBFs (Noto Sans Regular/Medium/Italic, SIL OFL, `fonts/OFL.txt`) and sprites (v3/v4, light/dark, 1x/2x; derived from MIT tangrams/icons); download ZIP and serve under your own path, then set style `glyphs: "/static/fonts/{fontstack}/{range}.pbf"` and `sprite: "/static/sprites/v4/light"`. `@protomaps/basemaps` npm package generates layers (`layers(source, namedFlavor('light'), {lang})`). https://github.com/protomaps/basemaps-assets , https://docs.protomaps.com/basemaps/maplibre
- **tile.openstreetmap.org default for an app**: Allowed for interactive viewing, but: HTTPS URL, visible attribution, distinct stable User-Agent (browsers fine; no generic python-requests/curl/okhttp UAs), valid Referer (no strict Referrer-Policy), honour cache headers (>=7 days otherwise). **Prohibited**: bulk download/pre-seeding/tile archives, offline "save area", no-cache headers, proxies that hide clients behind a generic identity. => A self-hosted app that loads tiles directly in the user's browser is OK; do NOT proxy/cache tiles server-side and do not prefetch. Not suitable as a heavy-use default for a public product; policy says "not for apps with significant traffic" implicitly. https://operations.osmfoundation.org/policies/tiles/
- **OpenFreeMap** (vector tiles, no key): ToS found only mention limits for offline downloads (3,000 tiles/50 MB per download, 4 parallel, unique UA); no general rate limit; "as-is, no warranties"; attribution + OSM credit expected [I]. https://openfreemap.org/tos/
- Suggested defaults: bundled/offline PMTiles extract if present; else OpenFreeMap (or OSM raster) as opt-in online fallback with attribution.

---------------------------------------------------------------------
## 5. Exports

### Immich
- **Upload**: `POST {server}/api/assets`, multipart form fields `assetData` (file), `deviceAssetId`, `deviceId`, `fileCreatedAt`, `fileModifiedAt` (required), optional `sidecarData` (an .xmp), `isFavorite`, etc.; auth header `x-api-key: <key>`; optional `x-immich-checksum` (sha1) for dedupe; the API key needs the `asset.upload` permission (API keys are created in User Settings > API Keys and can be scoped). Response gives id and status (`created`/`duplicate`). https://api.immich.app/endpoints/assets/uploadAsset (path/method itself from Immich's OpenAPI: assets controller [I]); API docs overview https://docs.immich.app/api/
- **Face regions import: YES, since v1.114.0 (Sept 2024)**: PR #6455 "feat(server): Import face regions from metadata" (merged 2024-09-04). Reads **MWG Regions** (Digikam/Lightroom style) from EXIF/embedded metadata and XMP sidecars; creates faces + people grouped by **Name**; needs normalized area coordinates and a Name per region. **Setting**: Administration > Settings > Metadata Settings (labelled "Import faces from metadata"/"Enable face import"), **disabled by default**. Limitations at release: assets with face metadata are skipped by face detection, those faces are not used by facial recognition clustering (only name matching), only Digikam-style MWG supported (not ACDSee's own tags). https://github.com/immich-app/immich/pull/6455 , discussion https://github.com/immich-app/immich/discussions/4348 . I could not read the very end of the PR page (later behaviour changes?) [?].
- Keywords: Immich reads tags in priority `digiKam:TagsList`, then `lr:HierarchicalSubject`, then `IPTC:Keywords` (not `dc:subject`!); writes `digiKam:TagsList` to sidecars. Sidecars: `IMG_0001.jpg.xmp` preferred, `IMG_0001.xmp` fallback. https://docs.immich.app/features/xmp-sidecars  => ImmaScan should write `XMP-digiKam:TagsList` and/or `IPTC:Keywords` plus `XMP-mwg-rs` regions.

### Google Photos Library API (2025 changes, effective 2025-03-31) [V]
- Removed scopes: `photoslibrary.readonly`, `photoslibrary.sharing`, `photoslibrary` (calls get 403 PERMISSION_DENIED). Remaining: `photoslibrary.appendonly` (upload bytes + create media items + create albums), `photoslibrary.readonly.appcreateddata`, `photoslibrary.edit.appcreateddata`. Read/list/search only for items **created by your app**. Sharing methods removed. Picker API is the new way to read user-selected items.
- **Upload is still allowed** with `appendonly` (two step: POST bytes to `/v1/uploads`, then `mediaItems:batchCreate`). https://developers.google.com/photos/support/updates
- Caveats [I, not verified this session]: OAuth consent screen/GCP project per self-hoster (app in "Testing" mode refresh tokens expire after 7 days; `appendonly` is a sensitive scope that needs Google verification for a shared client ID, so a distributed app cannot ship one client ID without review); API-uploaded files may lose some metadata (e.g. location) - test.

### iCloud Photos
- No official upload API (Apple documents only the icloud.com/photos web UI upload, JPEG only per Apple guide) [V via search: https://support.apple.com/kn-in/guide/icloud/mmb5dbaf376f/icloud]. 
- `icloudpd` is download-only [V]. https://pypi.org/project/icloudpd/
- **Surprise**: the maintained `pyicloud` fork (PyPI `pyicloud` 2026.11.2, MIT, repo timlaing/pyicloud) now documents Photos upload: `api.photos.upload(file_path, album=...)`, using Apple's `photosupload` webservice (replaced withdrawn `uploadimagews`); **only `.jpg/.jpeg` (image/jpeg)** accepted, others HTTP 415; asset appears after 14-20 s indexing. Unofficial/fragile (reverse-engineered web API, 2FA login flow, may break any time; Advanced Data Protection blocks web access [I]). https://github.com/timlaing/pyicloud/blob/main/docs/services/photos.md , https://pypi.org/project/pyicloud/
- Practical: offer "export folder (JPEG + XMP) to import via Photos app / icloud.com" as the supported path, pyicloud upload as experimental opt-in.

---------------------------------------------------------------------
## 6. Writing XMP-MWG regions and keywords from Python

- **exiftool (Perl) in container: recommended.** Debian bookworm `libimage-exiftool-perl`/`exiftool` = 12.57+dfsg, trixie 13.x; package is arch "all" (works on arm64, Perl only) [V via Debian tracker snippets: https://tracker.debian.org/pkg/libimage-exiftool-perl]. Supports mwg-rs struct writing:
  `exiftool -XMP-mwg-rs:RegionInfo='{AppliedToDimensions={W=6000,H=4000,Unit=pixel},RegionList=[{Area={X=0.3,Y=0.4,W=0.15,H=0.17,Unit=normalized},Name=Pedro,Type=Face}]}' file.jpg` (use the `=` form; X,Y are the **centre** of the region in MWG, normalized 0..1; Type values BarCode/Face/Focus/Pet; coordinates relative to the unrotated stored image per forum thread - verify with EXIF orientation). Struct-writing doc: https://exiftool.org/struct.html ; tag table https://exiftool.org/TagNames/MWG.html ; forum example https://exiftool.org/forum/index.php?msg=83984
  Keywords: `-IPTC:Keywords+=x -XMP-dc:Subject+=x -XMP-digiKam:TagsList+=a/b`.
  Python wrapper: `PyExifTool` 0.5.6 (Oct 2023, dual BSD / GPLv3+, needs ExifTool >= 12.15, persistent `-stay_open` batch process; pure python, arch-independent) https://pypi.org/project/PyExifTool/ ; or just `subprocess` with `-stay_open True -@ -` or `-@ argfile` (no dependency).
  Upsides: sidecar `.xmp` writing (`-o x.xmp`), tolerant of many formats, battle tested. Downsides: Perl runtime (+~30-40 MB w/ deps [I]), process spawn cost (mitigate with stay_open).
- **pyexiv2** 2.16.1 (PyPI, 2026-11-15): licence **GPLv3** (wraps GPL Exiv2); wheels: manylinux2014 **x86_64 and aarch64**, macOS arm64 (macosx_15_0), win_amd64, CPython 3.8-3.15 [V via PyPI JSON API]. Fine in container on arm64. Works with XMP struct keys (e.g. `Xmp.mwg-rs.Regions/mwg-rs:RegionList[1]/mwg-rs:Area/stArea:x`) but verbose and you must register the namespaces (`pyexiv2.registerNs`) [I]; GPLv3 linking matters if ImmaScan is not GPL-compatible (exiftool as separate process avoids this).
- **python-xmp-toolkit** (BSD) wraps Exempi (C++, BSD) via ctypes; needs libexempi in the image; last releases old (2.0.x, ~2020) [partial: PyPI JSON shows BSD, 'Production/Stable'; release date not read]. Handles structs via `set_property`/array functions with namespace registration but low-level; not recommended.
- Verdict: exiftool via subprocess (arm64 OK via apt). pyexiv2 is an option if you want no Perl and accept GPLv3.

---------------------------------------------------------------------
## Blockers / surprises (summary)
1. L3350 high-res over the network: closest model (L3250) is WSD-only in sane-airscan (eSCL "No"), WSD off by default, WSD may cap dpi at 100/300. L3350 eSCL status unknown -> must probe real device (`/eSCL/ScannerCapabilities`).
2. epsonscan2: network plugin is Epson-EULA binary (do not bundle), x86_64/armv7l only, no aarch64 -> unusable natively on Pi 64-bit / Apple Silicon (needs emulation). L3350 not confirmed in its model list.
3. Docker Desktop Mac/Windows: host networking does not give LAN multicast, USB passthrough effectively unavailable (USB/IP experimental) -> only manual-URL network scanning (bridge NAT) works there.
4. InsightFace (buffalo_l etc.) weights are non-commercial research only; Immich downloads at runtime and does not redistribute in the image. YuNet (MIT) + SFace (Apache-2.0) are the clean pair.
5. Immich imports MWG face regions only since v1.114.0 and the setting is off by default; Immich reads keywords from digiKam:TagsList / lr:HierarchicalSubject / IPTC:Keywords (not dc:subject).
6. Google Photos upload still works via `photoslibrary.appendonly` but cannot read back non-app items; iCloud has no official API, pyicloud fork has unofficial JPEG-only upload.
7. Protomaps planet now ~140 GB (docs say ~120); per-country sizes unverified (sandbox blocked running the pmtiles CLI).
