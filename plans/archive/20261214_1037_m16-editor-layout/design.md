# m16-editor-layout: design

Status: draft for user approval (2026-12-14). Mockups: `.superpowers/brainstorm/2904745-1797240984/content/` (`layout.html`, `layout-a-detail.html`, `place-picker.html`; local, not in git).

## Intent

On a phone the Review screen puts the photo's settings far below the photo, so every change means scrolling up to see its effect. The user wants an editor in the spirit of Instagram's: the photo stays in view, the tools sit next to or under it, and only the active tool's controls show. The user works mostly on a computer but also uses the phone; the two layouts need not be identical, each should suit its size (user, 2026-12-14).

The milestone also absorbs the Review items parked "(in m16)" in BACKLOG Fixes (loupe, before/after drag on touch, render status line, face-box undo, side margins) and redesigns place picking, which the user did not like.

## Goals

- Desktop (layout A, chosen by the user from three mockups): the photo fills most of the window on the left; a right panel holds a tab strip (Colour · Dust · Details · Faces · Crop/Rotate) and only the active tab's controls; "Ready ✓" pinned at the bottom of the panel; a filmstrip under the photo for previous/next. No page scrolling needed to edit one photo.
- Phone: the photo sticky at the top, the same tabs as a horizontal strip under it, the active tool's controls in a short panel below, and a bottom bar `‹ Ready ✓ ›`.
- Multi-select replaces today's separate batch view: Shift/Ctrl-click (desktop) or a select mode (phone) on the filmstrip picks several photos; the panel then shows batch actions (date, place, description, album, Ready for all).
- On the photo: the loupe is a lens that follows the mouse or finger (desktop and touch); the before/after compare moves by dragging its handle from where it is, never jumping to the touch point; a small spinner overlays a corner of the photo only when a render takes longer than ~300 ms (the "Rendered photo is updating…" line goes, nothing shifts).
- Faces tab: undo for a box moved or resized by mistake (at least one step), as a visible button and Ctrl+Z.
- Width: Review keeps the whole window width (the photo needs it), but its side padding and the header/nav alignment match the other screens (user accepted, 2026-12-14). This closes the BACKLOG margins item.
- Place picking (Details tab), as in `place-picker.html`, approved by the user: one panel with the search field, the result list and the map; offline results appear in the list and as markers on the map together; favourites first; arrow keys move through the list and pan the map; Enter or a click picks; a click on the map suggests the nearest known place and picks it. "Search online" (Nominatim) stays an explicit button.
- No separate Save step in Details: a picked place is saved at once with a "Saved · Undo" notice; date and description save when the field is left; an invalid date stays in the field with its error and is not saved. In multi-select the same panel writes to every selected photo, and Undo reverts all of them.
- Keyboard and screen-reader access kept: the tab strip is a proper `tablist`; existing shortcuts (Ctrl+Enter for Ready, arrows for previous/next where they exist today) keep working; axe clean in light and dark at 390 px and 1440 px.

## Non-goals

- No change to processing: colour presets, dust repair, face detection and rendering stay as they are; the editor only moves and re-hosts existing controls.
- Crop stays on the Split screen: the Crop/Rotate tab holds ±90° rotation and the "Edit split" link, not a new crop tool.
- No new gestures beyond the loupe and the compare handle (no pinch-to-zoom work unless the existing zoom already supports it).
- Gallery, Scan, Split and Settings are not redesigned here (Settings is m17).

## Anti-goals

- A layout where the photo shrinks to make room for controls on desktop (rejected option B's weakness).
- Losing an edit silently: autosave must never drop a value, and a failed save must show where the value was typed.
- Two codebases for desktop and phone: one component tree, laid out by CSS at a breakpoint.

## Constraints

- Next.js static export, PrimeReact, TanStack Query, next-intl EN/TR (every new string in both), MapLibre for the map; no new dependency unless a house component or the platform cannot do it.
- The API returns codes, not sentences; metadata saves go through the existing `useSaveMeta` / `PATCH /photos/{id}` paths. Undo of a place or date is a second PATCH with the previous value (no new API unless the builder finds one missing).
- Pi-class clients: no full-resolution image work in the browser beyond what the live preview does today.
- Hard rules from CLAUDE.md stand (no real photos or faces in fixtures or screenshots).

## Approaches considered (how it gets built)

1. **Rebuild the Review page around the existing panels (chosen, my call; the user handed over the how).** `review/page.tsx` becomes a layout shell (photo area, tab panel, filmstrip/bottom bar) laid out with CSS grid and one breakpoint; `ColourControls`, `DustControls`, `MetadataPanel`, `FaceEditor`/`FacePanel`, `AlbumMove` move into tab panels largely unchanged. Smallest change, keeps every tested behaviour.
2. PrimeReact `TabView` / `Sidebar` for the tabs and panel: less markup, but its styling and focus handling fight the app's own CSS, and a plain ARIA tablist is a few lines.
3. A new `/edit` route next to the old Review, switched over later: safest for rollback, but two screens to keep alive and a migration step for no user benefit.

## Decided

- Layout A (desktop) and the phone layout from `layout-a-detail.html`; the place picker from `place-picker.html` (user).
- Review uses the full width with the other screens' side padding (user accepted my proposal).
- Tabs: Colour · Dust · Details (date, place, description, album) · Faces · Crop/Rotate (my proposal, user approved the detailed mockup).
- Multi-select on the filmstrip replaces the separate batch view (my proposal, approved with the mockup).
- Spinner only after ~300 ms; nothing moves while rendering (BACKLOG item).

- Map click (user, 2026-12-14): the nearest place's name is looked up and saved with the point. Order: (1) an installed GeoNames pack covers the point → offline reverse lookup, new `GET /api/places/nearest?lat=&lon=` (nearest by distance within a radius the builder picks and states, e.g. 25 km; bounding-box prefilter on indexed lat/lon, no full scan on a Pi); (2) no installed pack has a place there → the same endpoint asks the configured Nominatim server's reverse lookup (through the existing outbound checks, only when online search is enabled) and the panel offers to download that country's pack (a button that starts the existing pack download job, or a link to Settings > Places); (3) neither gives a name → the point is saved with today's coordinate name. The response says which source answered (`local`, `nominatim`, none) and, for (2), the pack to offer. Tests for all three. The drag pin and the lat/lon fields stay as the keyboard route.

## Left to the builder

- The breakpoint value (start around 900 px) and the panel width; tab order on the phone strip.
- How the phone enters multi-select (a "Select" button on the strip is the expected answer).
- Which tab opens first for a photo (expected: Colour; remember the last one used within the session).
- How autosave reports a failed save next to its field, within the existing error-code pattern.

## Builder-check answers (my calls unless marked)

- Filmstrip content: today's model stays. The strip shows the current list (the Review queue, or the Ready list via the existing Review/Ready toggle, which moves to the top bar). Ready ✓ takes the photo out of the queue and opens the next one, as today; no ✓ marks in the strip.
- Multi-select: the photo area shows the selected photos as a grid of thumbnails; only the Details tab and Ready are active, the other tabs are disabled with a one-line hint ("one photo at a time"). Batch Details fields start empty as today; a field written applies to all selected photos.
- Batch Undo: no confirm step. Before a batch write the client keeps each photo's previous value of that field; "Saved · Undo" reverts each photo to its own value. Undo stays until the next write or a selection change (the notice itself fades after ~10 s but Undo stays reachable from the field).
- Ctrl+Z undoes face-box moves only while focus is in the Faces tab or on the photo in face mode, never inside a text field (fields keep native undo). Details Undo is the button only.
- Leaving a photo (arrow, filmstrip, Ready, tab switch) with a valid unsaved date or description saves it first; with an invalid date the move is blocked, focus goes to the field and its error is shown. Nothing is dropped silently.
- Page extras: the orientation-unsure and duplicate chips sit on the photo overlay (top left); "Edit split" and ±90° rotation are in the Crop/Rotate tab, and the `[` `]` rotate keys stay global; the Dust brush takes over the photo area as today, with its controls in the Dust tab.

## Tasks (to be detailed in plan.md)

- t01 mockups: done in this brainstorm (this document records the choice).
- t02 Review shell: desktop layout A and the phone layout, tabs, filmstrip with multi-select, Ready, margins.
- t03 photo overlays: loupe lens that follows pointer and finger, compare handle drag, delayed spinner, face-box undo.
- t04 Details tab: nearest-place endpoint (offline pack first, Nominatim reverse + pack download offer), integrated place search + map, autosave with Undo for place, date and description, batch writes.
- t05 visual pass at 390 and 1440 px, light and dark, EN/TR, axe clean; screenshots in the e2e shots spec updated.
