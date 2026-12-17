# m26-export — plan

Night run (user-approved 2026-12-17), BACKLOG `m26-export`. Implemented unattended by one agent in
`.claude/worktrees/m26` on `feature/m26-export`; rulings below are the agent's, recorded for the
maintainer's review at milestone exit.

## t01 pre-provisioned targets via `*_FILE`
- A target is declared whole in the environment of the `immascan` service:
  `IMMASCAN_TARGET_<ID>='{"kind": "sftp", "name": "NAS", "config": {...}}'` plus
  `IMMASCAN_TARGET_<ID>_SECRET_FILE` (password, API key or key passphrase) and, for SFTP,
  `IMMASCAN_TARGET_<ID>_KEY_FILE` (private key). The files are Docker secrets (`/run/secrets/...`).
- At start the API validates each declaration with the same `check_config` as the UI, reads the
  files once and seals them into the row with `/data/secret.key` like a typed secret
  (column `export_targets.provisioned` = `<ID>`, unique). The worker container needs nothing.
- Ruling (binding): the secret stays bound to the endpoint the environment names. The API never
  takes a file path, and PATCH/DELETE of a provisioned target answer 409 `target_provisioned`;
  a session holder cannot point a pre-provisioned secret at a server of their choice.
- Ruling: a declaration that is invalid or whose file cannot be read is skipped with a log line
  naming the `<ID>` and a code only (never a value or file content); the stored row stays as it was.
- Ruling: a provisioned row whose variable is gone becomes an ordinary target (editable, deletable);
  nothing is deleted at start (export history stays).
- Ruling: an SFTP host key pinned earlier stays while host and port are unchanged (as in PATCH); a
  `host_key` in the declaration wins. Secret files lose one trailing newline; key files are as is.
- Ruling: only `*_FILE` variants, no plain-env secrets (they show up in `docker inspect`).

## t02 SFTP key authentication
- New sealed column `export_targets.private_key` (migration 0012). `TargetOut.has_key`.
- With a key, the `secret` is the key's passphrase (ruling: no key + password combination).
  Setting a new key replaces the stored secret with the passphrase sent alongside (or none), so an
  old password is never taken for a passphrase.
- The key is checked when saved: OpenSSH or PEM, RSA/ECDSA/Ed25519; a key that cannot be read with
  the given passphrase is 422 `key_invalid`; an encrypted key without a passphrase is 422
  `key_passphrase_required`. At connect a key that no longer opens is `key_invalid`.
- The PATCH guard ("a stored secret must not go to a server the caller picks") counts a stored key
  like a secret: changing the endpoint of a key target needs the key itself again (a passphrase
  alone is not enough; coordinator security review), a password target needs the password.
- A passphrase sent for an unencrypted key is refused (422 `key_not_encrypted`), not ignored. Removing a key is not
  offered (skipped: re-create the target to go back to a password).

## t03 target edit form (web)
- PATCH already exists. One form component for add and edit; the kind is fixed when editing.
  Initial values come from `fields[kind]` only (so `host_key` is never sent back and the pin
  stays); blank secret/key inputs are left out (unchanged). Stored secrets show "stored, leave
  empty to keep". `secret_required` maps to its message. Provisioned targets show "set up in the
  compose file" and no Edit/Delete.

## t04 hint for a missing `/export`
- `FolderTransport` raises `export_root_missing` when the export root is not a directory (the image
  creates no `/export`, so an unmounted one is missing); `GET /api/targets/folder-root` answers
  `{ok, error}` with `export_root_missing` or `folder_not_writable`. The Export page shows the hint
  for the Folder kind and Folder targets. Saving a folder target never fails on it.

## t05 lossless export and master metadata
- `Options.format`: `jpeg` (default) or `tiff`. TIFF is made from `restore.process` (master +
  settings, never the stored JPEG render), 8-bit sRGB (the pipeline's contract; 16-bit masters are
  reduced like the JPEG), deflate + predictor, then tagged by exiftool like the JPEG (face regions
  included: same geometry). JPEG quality does not apply.
- The master sent with "include master" is a tagged copy: date, place, description, keywords and
  person names, but no face regions (ruling: the boxes are on the oriented, restored image; the
  master is never rotated). `strip_faces` drops the names there too. The stored master is untouched.
- The Immich ident of the TIFF is `<photo id>-tiff` so a duplicate answer for the JPEG cannot mark a
  TIFF done.
- shortcut: export temp files stay in `/tmp` (tmpfs in the compose example, so RAM): a lossless
  send holds at most two full-size TIFFs there at once; move it under `/data` if a Pi runs short.

## Docs
CHANGELOG `[Unreleased]`, README (export setup: `IMMASCAN_TARGET_*`, SFTP keys, TIFF option,
the `/export` hint; drop "master files carry no metadata"), DECISIONS one line per ruling group,
BACKLOG m26 entry removed.

## Status
All of t01-t05 implemented on `feature/m26-export`; nothing skipped. Not checked: real SMB/FTPS/Immich servers, the UI in a browser (build, lint, typecheck and logic tests only), TIFF size and time on a Pi.
