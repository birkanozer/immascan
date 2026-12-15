# m17 settings redesign: design

Approved by the user on 2026-12-14 (mockup `m17-settings.html` in the brainstorm companion). The user handed the how to the main loop; every point below not marked "user" is the main loop's call.

## Intent

Settings has six tabs and its help texts sit far from their fields. The user wants fewer, clearer pages, map downloads they can watch and cancel, and every help text right next to its field.

## Decisions

- (user) Scanners stays its own page. Drivers and Platform merge into one page; Places and Maps merge into one page. Tabs: General, Scanners, Drivers & platform, Places & maps.
- Drivers & platform (`/settings/drivers`): sections in this order: This installation (architecture, version, worker, SANE backends, USB, mDNS), Scanner drivers (status, upload), Detected scanners and support (the drivers page's per-model list and brands). Every fact the two pages show today stays; duplicates are shown once.
- Places & maps (`/settings/places`): sections Place packs, Offline map regions (with the download list), Online (online tiles + source URL, Nominatim + URL). Every control the two pages have today stays.
- Old URLs `/settings/platform` and `/settings/maps` stay as tiny client pages that replace the location with the merged page (`/settings/drivers`, `/settings/places#maps`); static export has no server redirects. In-app links to them are updated.
- Map downloads: under the region form, a list of this install's region downloads that are queued, running, or ended in the last session view: name, zoom, a progress bar with percent and MB, and Cancel while queued or running. Several regions queue back to back (the job queue already runs them one after another). A cancelled download removes its partial file and shows "cancelled".
- Progress and cancel on the job system, no migration: a handler reports progress through a helper that writes `Job.progress` only while the run still owns the job (same guard as `jobs.owns`) and tells the handler when it no longer does. `POST /api/jobs/{id}/cancel` marks a queued or running job failed with error `cancelled` and clears its owner; the running handler sees it at its next progress report, stops, and cleans up. Only kinds that opt in are cancellable (`tile_region`, `geo_pack`); others get 409.
- Help-text pattern on every settings form: a short grey line directly under the label, linked to its control with `aria-describedby`. No tooltips (they do not open on touch). Section intros stay as one line under the section heading.

## Non-goals

No change to what any setting does; no Scanners page change (m21 does that); no cancel for scans, imports, exports or renders.
