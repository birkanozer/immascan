# m42: download photos in the browser

User request (2026-12-31): a direct download on the Export page, up to 50 files at once, without any export target. Minor version, then the running stack is updated.

## What the user sees
- The Target list on the Export page always starts with "This computer (download)". It is preselected when no target exists; otherwise the first saved target stays the default.
- Same options as an export: output format (or "as set for the album or scan"), JPEG quality, lossless master too, without names and face regions.
- At most 50 photos at once. With more ticked, the button is off, the reason is next to it, and "Select the next 50" ticks the first 50 that this page has not downloaded yet.
- Videos are not part of it (they have a download of their own in Review); with a video ticked the button is off with the reason.
- The page shows the progress. When the files are ready there is a real link "Download"; no script starts it (a browser may block that minutes after the click). It survives a reload of the tab. Photos that failed are listed with the reason; the others can be downloaded.
- Exactly one file: that file. More: one ZIP.

## Rules
- A download never counts as an export: no `exported` status, no `exports`, `export_hashes` or `known_files` row. The server cannot know that the browser saved the file, and cleanup deletes exported photos.
- The files are made by a job (`photo_download`) on the data volume and removed after 6 hours (at the next download, at start and in the daily cleanup).

## API
- `POST /api/downloads` `{photo_ids: 1..50 unique, options: Options}` → 202 `{job_id}`. 409 `photo_not_ready`; 422 `video_not_downloadable`.
- `GET /api/downloads/{job_id}` → `{status, error, progress, ready, count, size, name, failed: [{photo_id, error}]}`. `ready`: the job is done and its files are still there. `count` files, `size` bytes, `name` of what the link gives (null while not ready). 404 `job_not_found` for another kind of job too.
- `GET /api/downloads/{job_id}/file` → the file, or a stored ZIP streamed from the files. 409 `download_not_ready`; 410 `download_gone`.

## How
- `data/downloads/<job id>/` (not `data/work`: `video_scan._sweep` empties that). One finished file per photo (two with the master), written to a temporary name and renamed. No ZIP on disk: the route streams one, with the `_Pipe`, `_entry` and `Names` of `disc_files.py`.
- The format of each photo is fixed in the payload at the POST (scan, else album, else JPEG), with the query of `create_exports`.
- Progress lives in the payload (`jobs.remember`: next photo, files, failed). The job gives the worker back after a slice (`jobs.Again`), like the export.
- A free-space check before each photo: too little fails the job with `disk_full` and removes its files.
- Every photo failed: the job fails with `download_failed`. A retry starts from nothing.

## Not built
Videos, resume of a broken download, a list of old downloads.
