# m23-compare-ab — design

User request 2026-12-16/17 (Turkish, recorded in English). Approved mock-up: https://claude.ai/artifact/43WcJp4yJccV31draKAK9k (private).
Goal: compare colour looks with each other, not only with the original: preset vs preset; tone kept vs not; with vs without local contrast; any mix (colour X + local contrast vs colour Y without); before vs after a manual Advanced change.

## Compare sources
- Right side: always "Now" (the settings being edited).
- Left side, chosen on the compare bar: Original | Pinned look (A) | Before last change.
- Pin this look: stores the whole look (preset, keep tone, local contrast, strength, Advanced) as A. Per photo, kept in the browser, cleared when leaving the photo.
- Before last change: the look that was on screen just before the most recent edit. Every edit (preset tap, tone or local contrast toggle, strength, Advanced slider or field) records the look it replaced; a slider drag counts as one edit, from where the drag started; a look must have rested 400 ms to count (`lib/looks.ts`), so clicking quickly through presets compares with where you began. A new photo starts with none, and the left side falls back to Original.

## Labels when many settings differ
One line per side, never wrapping: the preset name plus a chip "+N" for the other settings that differ between the two sides. Tapping (or hovering) the chip opens a small popover listing only the differing settings as "A → Now" rows. Identical settings are never listed.

## Alternate (auto swap)
An "Alternate" toggle on the compare bar crossfades between the two sides every 2.5 s (0.4 s fade) on the full photo, with a side label showing which is up. Off by default; a tap on the photo or the toggle stops it; stops when the tab is hidden; `prefers-reduced-motion` gives a hard cut. The divider slider stays the default.

## Local contrast in the preview
Colour-only looks stay instant in the browser (LUT). A look with local contrast comes from a new `POST /api/photos/{id}/colour/preview` (settings in the body, JPEG at preview size, no job, short spinner on that side, cached per look in the browser; pyvips on the preview, no full-res arrays). "Show what changed" then also sees local contrast.

## Show what changed
Works on whichever two sides are compared; at most the two most obvious regions (v1.15.0 rule).

## Unified, Instagram-like Review layout (phone and desktop)
- Phone: the photo is pinned at the top (about 55 % of the height) and never scrolls away; only the panel under it scrolls. The compare bar sits on the photo's bottom edge.
- Colour tab: a horizontal strip of preset thumbnails (the photo itself in each preset, drawn in the browser through each preset's colour table at thumbnail size) with the name under each; tap applies, hold peeks on the big photo; a look-alike preset gets a "same as X" badge.
- Below the strip, edit tools as an icon row (Tone, Local contrast, Strength, Advanced); one tool open at a time, its control in place, like Instagram's Edit.
- Desktop: same components, photo left, panel right; one design, not two.
- Checked in the real app on the dev server with Playwright at 390 px and 1440 px (EN/TR, light/dark), screenshots in the release report.
