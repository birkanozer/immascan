# Scanner brands beyond Epson: vendor Linux drivers (m18 t04)

Date: 2026-12-14. Desk research only; no HP, Canon or Brother device was tested. Purpose:
decide how Settings › Scanner drivers could take a second brand later, and which vendor files
ImmaScan may ship or must take as a user upload (like Epson Scan 2).

**About the sources.** Each claim names its source. Some official pages refuse automated
fetches. These include HP's developer site, Epson's support pages and download center, and
Brother's licence pages; some are 403 to scripts, others 404. Claims that rest only on such a
page, or on a search-engine summary, are marked **unverified**, with the URL that was tried.
Debian package pages and Debian's copyright files are used where the vendor page could not be
read.

## What already works without a vendor driver

ImmaScan's app image installs `sane-utils` and `sane-airscan` (docker/Dockerfile). So two kinds
of scanner need no driver page at all:

- **Network scanners that speak eSCL (AirScan) or WSD.** sane-airscan implements both protocols
  and was "successfully tested with many devices from" Brother, Canon, Dell, Epson, HP and
  others, without vendor software. It is GPL-2.0. Source:
  https://github.com/alexpevzner/sane-airscan
- **USB and network scanners known to the free SANE backends** (`libsane1`, built for amd64 and
  arm64, among others). Source: https://packages.debian.org/trixie/libsane1
  - Canon's `pixma` backend covers "Canon PIXMA / i-SENSYS / imageCLASS / imageRUNNER
    multi-function devices" (plus CanoScan, MAXIFY, PIXUS), over USB and Canon's BJNP/MFNP
    network protocols. It also warns that Canon "seems to be dropping support for these
    protocols in recent scanners". Source:
    https://manpages.debian.org/trixie/libsane-common/sane-pixma.5.en.html
  - Epson's older models use `epson2` (Perfection, Expression, GT, CX/DX/RX and others). Source:
    https://manpages.debian.org/trixie/libsane-common/sane-epson2.5.en.html

A vendor driver is only needed for devices that neither covers. The L3350 over USB is one such
device; over Wi-Fi it works through eSCL.

## Per brand

| | Epson (supported) | HP (planned) | Canon (planned) | Brother (planned) |
|---|---|---|---|---|
| Driver | Epson Scan 2 (SANE backend `epsonscan2`) | HPLIP, SANE backend `hpaio`; optional proprietary plug-in | ScanGear MP (`scangearmp2`) | brscan4 / brscan5 (SANE backends) |
| Licence | Core LGPL-2.1+; non-free plug-in under Epson's EULA | HPLIP GPL-2+, SANE parts Expat (MIT); plug-in proprietary | Canon EULA; some modules GPL-2 | GPL plus Brother's own licence (unverified) |
| Ship in the image? | No: user upload (plug-in EULA, Epson files) | **Yes for HPLIP and hpaio** (in Debian main); plug-in: user download only | No: user upload (EULA forbids distribution) | No: user upload (binary, not redistributable per Gentoo) |
| amd64 / arm64 | amd64 bundle; arm64 from source, no plug-in | HPLIP both (Debian); plug-in has arm64 builds (unverified) | "Linux 64bit" deb from Canon; aarch64 only from a community build | amd64 (and i386) only |
| Linux CLI | `scanimage` | `scanimage`, `hp-scan` | `scanimage` via a SANE backend (community build) | `scanimage` |

### Epson: Epson Scan 2 (supported, m12/m18)

- **Driver and packages.** Epson ships a deb bundle (core and non-free plug-in) for x86_64, plus
  a source tarball. The source builds on arm64 without the plug-in. Source: ImmaScan's own
  inspection of the genuine 6.7.80 and 6.7.94 files, recorded in
  `reports/20261210_0112_l3350-probe/report.md` and the m18 implementation log. Epson's
  download center blocks automated lookups (https://download-center.epson.com/search/, HTTP 403
  to scripts).
- **Licence.**
  - Core: LGPL-2.1+.
  - Plug-in: COPYING.EPSON allows personal use at one location and forbids redistribution,
    modification and reverse-engineering.
  - So the files are a user upload only, hash-checked. Source: the licence files inside the
    genuine bundle, as summarised in the m01 probe log. Epson's Linux page could not be fetched
    (https://support.epson.net/linux/en/epsonscan2.php, HTTP 403; **unverified** online).
- **USB support list.** Each release lists the USB product ids its finder matches (`ESProductID`
  in its model files); model names in those files are hashed. Source: the Epson Scan 2 source,
  `src/Controller/Src/ModelInfo/ModelInfo.cpp`, in the 6.7.94 source tarball.

### HP: HPLIP (planned)

- **Driver.** "HPLIP supports printing on most HP inkjets and many LaserJets, and scanning,
  faxing, and photo-card access on most HP multi-function printers". The SANE backend `hpaio`
  ships as `libsane-hpaio`. Sources: https://packages.debian.org/trixie/hplip and
  https://packages.debian.org/trixie/libsane-hpaio
- **Licence.** Debian's copyright file gives `Files: *` GPL-2+ and `scan/sane/*` Expat. The
  proprietary plug-in objects (`prnt/plugins/*.so`) are removed from the Debian source
  (`Files-Excluded`). Source:
  https://metadata.ftp-master.debian.org/changelogs//main/h/hplip/hplip_3.22.10+dfsg0-8.1+deb13u1_copyright
- **Redistributable.**
  - HPLIP and `hpaio` are in Debian main, so ImmaScan could install `libsane-hpaio` in the
    image with no user upload (source: the Debian package pages above).
  - The plug-in is downloaded and installed by `hp-plugin` ("HP Proprietary Plugin Download and
    Install Utility"; source: https://manpages.debian.org/jessie/hplip/hp-plugin.1.en.html).
    Some models need it for scanning, for example the LaserJet M1522nf (source:
    https://wiki.gentoo.org/wiki/HPLIP). So it would be a user download, like Epson's plug-in.
  - HP's own plug-in page could not be read (https://developers.hp.com/node/4084, HTTP 403).
    Its licence terms are **unverified**.
- **Architectures.** `hplip` and `libsane-hpaio` are built for amd64, arm64, armhf and others
  (source: the Debian package pages above). Plug-in arm64 builds are reported by a distribution
  package (https://openmamba.org/en/rpms/base/hplip-plugin/aarch64, listed as aarch64);
  **unverified** beyond that listing.
- **CLI.** `hp-scan` is a "SANE-based scan utility for HPLIP supported all-in-one/mfp
  devices"; `scanimage` works through `hpaio`. Source:
  https://manpages.debian.org/trixie/hplip/hp-scan.1.en.html

### Canon: ScanGear MP (planned)

- **Driver.** Canon offers `scangearmp2-4.91-1-deb.tar.gz` for "Linux 64bit" (system
  requirement Ubuntu 26.04 64-bit) for many PIXMA, MAXIFY, CanoScan and E-series models. The
  page does not name a CPU architecture. Source:
  https://asia.canon/en/support/0101282001?model=PIXMA+G3730
- **Licence.**
  - Canon's EULA: "You shall not distribute, assign, license, sell, rent" the content. It also
    bars reverse-engineering and limits use to "personal, non-commercial use".
  - Some modules are under GPL v2, one with a linking exception.
  - So it is a user upload only. Source: the same Canon page.
- **SANE and CLI.** Canon's package is its own GUI scanner program. A community project builds a
  SANE backend (`canon_pixma`) from the scangearmp2 source, with prebuilt aarch64 packages for
  some distributions. It has mixed licences: the SANE parts are GPL, and Canon's libraries "can
  be used and redistributed but not decompiled" (per its README). Source:
  https://github.com/Ordissimo/scangearmp2. That is not Canon's own download, so it would need
  its own allowlist and legal review before ImmaScan accepts it.
- **Architectures.** Canon's page says only "64bit"; arm64 only via the community build above.
  For many models the free `pixma` backend (in the image already) is the better route.

### Brother: brscan4 / brscan5 (planned)

- **Driver.** Brother publishes brscan4 as .deb packages for i386 and amd64:
  - https://download.brother.com/pub/com/linux/linux/packages/brscan4-0.4.11-1.amd64.deb
  - https://download.brother.com/pub/com/linux/linux/packages/brscan4-0.4.11-1.i386.deb

  Both are listed at https://slackbuilds.org/repository/15.0/system/brother-brscan4/, which
  calls itself "merely a repackaging of the official 'deb' package". brscan5 (newer models) is
  amd64 only in Gentoo's package (`KEYWORDS="-* ~amd64"`, source
  `https://download.brother.com/welcome/dlf104033/brscan5-….amd64.deb`). Source:
  https://gentoo.cs.nycu.edu.tw/gentoo-portage/media-gfx/brscan5/brscan5-1.6.2.0-r1.ebuild
- **Licence.**
  - Gentoo marks brscan5 `LICENSE="Brother"` and `RESTRICT="bindist mirror"`, so distributions
    do not redistribute the binary. Source: the same ebuild.
  - Brother's own agreement page could not be read
    (https://www.brother.com/agreement/English_sane/agree.html, HTTP 404), so the exact terms
    are **unverified**. Treat it as user upload only.
- **Architectures.** amd64 (and i386 for brscan4). No Brother arm64 package was found:
  **unverified** absence, via a search of Brother's and distributions' pages. Brother's support
  home is https://support.brother.com/g/b/index.aspx (model-specific downloads).
- **CLI.** brscan registers as a SANE backend, so `scanimage` applies. Brother's own CLI was not
  checked.

## What this means for ImmaScan

1. **Brand structure (built in m18 t04).** `drivers_allowlist.json` carries `brands`: name,
   driver, official site and status. Epson is supported; HP, Canon and Brother are planned. The
   page lists them and links each to its own site (user decision 2026-12-14), and the files
   carry their brand.
2. **HP first, cheaply.** `libsane-hpaio` is free software in Debian main for amd64 and arm64.
   It could go into the app image as a normal dependency (licence GPL-2+/Expat, linked only
   through SANE's dll loader). That needs no upload flow. The proprietary plug-in would follow
   Epson's pattern (user upload or download, licence acceptance), only for models that need it.
   This should be tested with a user who owns an HP all-in-one.
3. **Canon and Brother would be user uploads like Epson** (EULA / bindist restrictions), and
   amd64 only. Most Canon devices are covered by `pixma`, and network models of all three
   brands by eSCL (sane-airscan), both already in the image. Build their upload flow only when
   a user has a device that needs it, and test it with that user.
4. **Per-brand allowlist data.** Each brand needs its own preparation step: Epson unpacks
   debs; Brother would too; Canon may need the community SANE build. The model table and
   release ids stay per brand. The script `scripts/driver_allowlist_add.py` is Epson-specific
   today.

## Not verified here

- HP plug-in licence text and its arm64 build (HP's site refuses automated fetches).
- Brother's current licence text and any arm64 build.
- Canon ScanGear MP's CPU architecture beyond "64bit".
- No device of these brands was tested.
