# Epson EcoTank L3350 — scanner probe (Wi-Fi)

Date: 2026-12-10. Device on the home LAN (address not recorded). Test material: real prints;
no image from the probe is stored in the repo.

## eSCL (AirScan) over Wi-Fi

| Item | Result |
|---|---|
| Endpoint | `https://<ip>/eSCL/` only. Plain HTTP returns 404. Self-signed certificate. |
| Model string | `EPSON L3350 Series`, eSCL versions 1.5 and 2.9 |
| Source | Platen (flatbed) only, max 2550 × 3510 in 1/300 in (216 × 297 mm) |
| Resolutions | 100, 200, 300, 600, 1200 dpi (max optical 1200) |
| Colour modes | RGB24, Grayscale8, BlackAndWhite1 |
| Intents | Document, TextAndGraphic, Photo, Preview |
| Formats | `image/jpeg`, `application/pdf` only. No PNG or TIFF: **every network scan is JPEG.** |
| JPEG quality | `CompressionFactor` 1–3, default 2. Default gives luma quantisation [13, 9, 8, …] (about quality 60–65, 0.7 MB per A4 at 300 dpi). **Factor 1 gives [3, 2, 2, …] (about quality 92, 1.8 MB per A4 at 300 dpi).** |
| Timing (A4, colour, Photo intent) | 300 dpi ≈ 22 s, 600 dpi ≈ 107 s (through sane-airscan) |
| Busy handling | An eSCL job stays "Processing" and the scanner answers 503 until the client reads `NextDocument` again and gets 404. Clients must always finish a job. |

## sane-airscan

- Works with a manual device line (`"L3350" = https://<ip>/eSCL, eSCL`, discovery off).
- Exposes resolution, mode, intent, geometry, brightness/contrast/gamma.
- **Does not expose `CompressionFactor`**, so scans come at the default (lossier) JPEG quality.

## Conclusions

1. Wi-Fi scanning of the L3350 is usable at up to 1200 dpi, but only as JPEG.
2. For best quality ImmaScan should drive eSCL directly (HTTPS, `CompressionFactor` = minimum,
   `Intent` = Photo) instead of going through sane-airscan, and always finish jobs.
3. SANE stays the path for USB scanners and non-eSCL devices.
4. The test page holds two white-bordered prints on the white lid, rotated 90° and 180°, with a
   printed date and place on the border: a good hard case for splitting and orientation, and a
   hint that OCR of border text could pre-fill metadata (backlog idea).

USB (free SANE backends, epsonscan2): pending; the cable will be connected next.

USB result (probe, 2026-12-10): the free SANE backends (epson2, epsonds, also with a manual `usb 0x04b8 0x1407` line) do not find the L3350 (USB id 04b8:1407), and epsonscan2 6.7.80.0 does not list the device either (`scanimage -L` finds nothing). Version 6.7.93.0 could not be downloaded without a browser, so it was not tried; retest it when possible. Wi-Fi eSCL remains the way to scan with this model.
