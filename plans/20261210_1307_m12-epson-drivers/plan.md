# m12-epson-drivers — Epson Scan 2 driver onboarding

Outcome: a user with an Epson scanner that only Epson's own driver supports (e.g. EcoTank L3350
over USB) can drop the official Epson Scan 2 files onto an onboarding page, and ImmaScan then
scans through that driver in lossless TIFF, over USB and (amd64, with the network plugin) Wi-Fi.
No terminal, no rebuild of the published image, no redistribution of Epson files.

User decisions (2026-12-10): driver-preparation container, not the app container; prefer the
premade packages; only official Epson files (checksum allowlist).

## Facts from the probe (epsonscan2 6.7.94.0, L3350 = USB 04b8:1407, model ES02AC)

- USB and network both give lossless 8-bit TIFF; 600 dpi full bed 4800x6600, ~95 MB, ~95-100 s.
  48-bit aborts the driver (the L3350 has none): never offer it for this model.
- Use the SANE route (`scanimage -d epsonscan2:...`); the Qt GUI/CLI is not needed. Device names:
  USB `epsonscan2:<model>:...`, network `epsonscan2:networkscanner:esci2:network:<ip>`.
- Not relocatable: the trees must appear at `/usr/lib/x86_64-linux-gnu/epsonscan2`,
  `/usr/share/epsonscan2` and `/usr/libexec/epsonscan2-ocr` (network needs the last). Read-only is fine.
- The app image needs: `/usr/lib/x86_64-linux-gnu/sane/libsane-epsonscan2.so.1` ->
  `../epsonscan2/libsane-epsonscan2.so`, `/etc/sane.d/dll.d/epsonscan2`, libusb-1.0-0, libjbig0,
  psmisc. A writable HOME for `~/.epsonscan2/Network/epsonscan2.conf` (network IP list).
- USB: `--device /dev/bus/usb` plus group 7 (lp). A stuck device ("Unable to send data") recovers
  with a USB reset; the app retries once after a reset.
- Licences: core package LGPL/GPL parts (loaded only by `scanimage`, a subprocess: no linking);
  the network plugin is under Epson's EULA (personal use, no redistribution, no modification).
- arm64: no plugin (amd64 only) so Wi-Fi via epsonscan2 is amd64-only; arm64 USB needs a source
  build (cmake configures under qemu; build only the SANE backend targets).

## Design

- Files: uploads go to `/data/drivers/incoming/`; accepted files to `/data/drivers/files/`
  (by sha256). Prepared trees to `/data/drivers/epsonscan2/<sha-of-inputs>/{lib,share,libexec}` with
  a `current` pointer and a `manifest.json` (inputs, arch, version, prepared_at).
- Allowlist: `apps/api/src/immascan_api/drivers_allowlist.json` (name, version, arch, kind
  bundle|source|plugin, sha256, size, source page URL). Starts with the 6.7.94.0 x86_64 deb bundle
  (c576ddf6f2478f3598791cdb52f9ae6e37476e653bb7ec6c7b568bcc090d9311) and the source tarball
  (4fbf42d00b6d2078719a655158c677c9cccce6b53e56bc1ca89c97bab26f0350). Unknown hash = refused with
  a clear message; adding versions is a code change (reviewed, released).
- Preparation container `immascan-drivers` (new image, amd64 + arm64): one-shot compose service
  that runs before the app (`depends_on: condition: service_completed_successfully`). No network
  (`network_mode: none`), non-root, read-only rootfs except `/data/drivers`. amd64: unpack the
  bundle's debs with `dpkg-deb -x` (never maintainer scripts). arm64: build the SANE backend
  from the source tarball (toolchain lives only in this image). Skips work when the manifest's input
  hashes match. Exits 0 with "nothing to do" when no files are present.
- App container: compose mounts `/data/drivers/epsonscan2/current/*` read-only at the three
  system paths (bind mounts of subfolders of the data volume); the image gains the symlink, the
  dll.d entry, libjbig0 and psmisc (libusb is there). HOME points to a writable data subfolder.
  When the trees are absent the backend is simply not loaded (no change for other users).
- App: scanner kind `epsonscan2` (USB device or network IP), discovered through `scanimage -L`
  once the driver is present; scans ask for TIFF, full bed, 8-bit; reset-and-retry once on the
  known USB stall. Platform page: driver status (absent / prepared version / failed with log tail).
- Onboarding page (Settings > Scanner drivers): per-platform link to Epson's download page,
  drag-and-drop, per-file result (accepted/unknown/duplicate), licence notice for the plugin EULA
  with an explicit "I accept Epson's licence" checkbox before the plugin is used, and the
  instruction to restart (`docker compose up -d`) so the preparation container runs; the app
  cannot restart containers itself (no Docker socket, by design).

## Tasks

- t01 allowlist + upload API (`POST /api/drivers/files`, list, delete) + onboarding page, EN/TR.
- t02 preparation image + script (amd64 deb unpack; arm64 source build of the SANE target),
  manifest, idempotence; tests with a synthetic deb/tarball (real Epson files never in git).
- t03 app image glue (symlink, dll.d, libs, HOME), compose mounts in deploy/ and compose.dev.yaml,
  `epsonscan2` scanner kind, TIFF scans, reset-and-retry, platform page status.
- t04 end-to-end on this host with the user's L3350 (USB and Wi-Fi), docs (deploy/README, user
  guide, platform matrix), CHANGELOG.

## Risks / open

- Bind-mounting subfolders of a volume that the prep container fills: needs a host path layout
  (the default compose uses a bind mount for /data already). Docker Desktop (Mac) users are arm64
  or amd64 VMs: USB passthrough is not available there; document as Linux-only for USB.
- arm64 build time on a Pi (est. 20-40 min once); done once per version.
- Epson may change file names/hashes per release: the allowlist must be updated per version.
