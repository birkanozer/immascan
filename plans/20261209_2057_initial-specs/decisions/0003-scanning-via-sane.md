# 0003 — Scanning via SANE (scanimage subprocess); import as first-class input

- Status: accepted, device verification pending (m1)
- Context: Must be scanner-agnostic. eSCL is the common network protocol, but the reference L3350's sibling (L3250) is WSD-only at ≤300 dpi; epsonscan2 is amd64-only with a non-free network plugin; Docker Desktop has no mDNS or USB.
- Decision: SANE with sane-airscan + stock backends inside the image, driven by `scanimage`. Manual eSCL URL for non-Linux hosts. epsonscan2 as a user-built amd64 image variant, never redistributed. File import works everywhere and gets the same pipeline.
- Consequences: Platform matrix must be shown in README and app. If the L3350 cannot deliver lossless ≥600 dpi over the network, the documented path for it is USB on Linux or import.
