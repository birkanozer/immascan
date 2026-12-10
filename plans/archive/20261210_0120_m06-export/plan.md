# m06-export — plan

Outcome: ready photos are sent to a local folder, SMB, FTP/FTPS, SFTP or Immich as background
jobs with per-photo status and retries, and cleaned up afterwards by the user's chosen policy.
Estimate: ~3 h (3 tasks). Actual: (filled at release).

Inputs: specs (01 FR-50..54, 03 export_targets/exports/export_hashes + cleanup rules, 04 export
secrets, 06 Export endpoints, 07 Export screen + Settings cleanup), research platform report §7
(Immich `POST /api/assets`, `x-api-key`, face import since v1.114).
Schema exists (m01/t02).

## Rulings
- Parallel with m02/m04 on its own branch. The file to export comes from
  `export_file(photo) -> Path`, which for now copies the render (or master) into a temp file;
  m04's metadata writer plugs into that function when both have landed.
- Secrets: Fernet with a key derived from `<data>/secret.key` (HKDF, separate context from the
  session MAC); write-only in the API; `*_FILE` env pre-provisioning deferred unless trivial.
- Libraries: smbprotocol (`smbclient` high-level API), stdlib ftplib (FTP + FTP_TLS), paramiko
  (SFTP), httpx (Immich). Host key policy for SFTP: trust-on-first-use with the fingerprint
  stored on the target and shown in the UI; mismatch = error.
- A photo is marked exported only after the target confirms (file size check / HTTP 201/200
  with asset id); duplicates on Immich (`status: duplicate`) count as done.
- Cleanup: implements 03-data-model rules exactly; keeps people, samples, embeddings,
  export_hashes, places.

## Tasks
- t01 targets + folder/SFTP/FTP: targets CRUD + test connection, encrypted secrets, export job
  with per-photo exports rows, retries, filename template (date, place, sequence), folder
  (bind mount path validation: must stay under a configured root), SFTP, FTP/FTPS; tests with
  temp dirs, a paramiko in-process SFTP server or mocks, pyftpdlib test server if light.
- t02 SMB + Immich: SMB via smbprotocol (tests mocked), Immich upload (multipart, deviceAssetId,
  fileCreatedAt from photo date), API-key secret, face-import hint in the UI; httpx MockTransport
  tests.
- t03 cleanup + UI: cleanup policies (auto / manual / after_days daily job), "Clear exported",
  export_hashes kept; Export screen (targets list, add/test, choose photos, options: JPEG quality,
  include master, strip faces), per-photo progress; Settings → cleanup policy.
