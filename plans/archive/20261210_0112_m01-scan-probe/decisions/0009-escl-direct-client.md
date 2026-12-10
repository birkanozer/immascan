# 0009 — eSCL is driven directly (httpx), SANE stays for USB; scans are stored as received

- Status: accepted (m01 probe, Epson L3350 over Wi-Fi); amends [0003](../../archive/20261209_2057_initial-specs/decisions/0003-scanning-via-sane.md)
- Context: The probe (`reports/20261210_0112_l3350-probe/report.md`) showed that the L3350 answers eSCL on HTTPS with a self-signed certificate, delivers only JPEG and PDF, and that its JPEG quality is set by `CompressionFactor` (default about quality 60, factor 1 about quality 92). sane-airscan does not expose `CompressionFactor`. The device also stays busy (503) until a job is read to its 404 and deleted.
- Decision:
  - eSCL network scanners are driven by our own client (`escl.py`, httpx): `Intent` Photo, `CompressionFactor` at the device minimum, the whole platen, lossless format first, and every job always finished (`NextDocument` until 404, then delete). sane-airscan and `escl` are switched off in ImmaScan's private SANE config (they would list the same device twice); SANE (`scanimage`, subprocess only) remains the path for USB and non-eSCL devices.
  - Scanners are added by URL. mDNS discovery is deferred, so the platform matrix says "planned" for it.
  - TLS verification is on by default and is turned off only for a device the user confirmed as self-signed, stored per scanner, never globally.
  - A device is untrusted input. The host is resolved once per request sequence and must be a LAN address (RFC 1918 / ULA); requests connect to that IP with the original `Host` header and SNI name, redirects are never followed, the job URL is rebuilt on the pinned origin from the `Location` path only, and responses are size- and time-bounded.
  - Scan bytes are stored exactly as received (no re-encoding); previews are separate files.
  - libvips comes from the `pyvips-binary` wheel (LGPL, bundled), not from Debian's package, which links GPL libraries; untrusted libvips loaders are blocked and only the JPEG, PNG and TIFF loaders are reachable, after a magic-byte check.
- Consequences: Network scans of the L3350 are JPEG only (documented in the platform matrix). The client must be re-verified against each new device family. The image does not rely on sane-airscan for anything the user sees.
