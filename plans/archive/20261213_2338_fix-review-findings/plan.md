# fix-review-findings — small fixes from the user's first real review (v1.6.2)

Class: patch batch (one branch `fix/review-findings`, one implementer, one reviewer). Items come
from BACKLOG `## Fixes`; the ones marked "(in m16)" are NOT part of this batch (m16 rebuilds Review).

## Items
1. **Page margins**: Review and Gallery use a different side margin than the other pages. Use the
   same page container as the rest of the app (find the shared layout wrapper, reuse it).
2. **Maps country dropdown**: picking a country fills the name, but the dropdown keeps showing "–".
   The selected value must stay shown (likely a controlled-value / option-value mismatch).
3. **Places pack order**: the GeoNames pack dropdown must sort by the shown, localised name with
   `Intl.Collator(locale)` (Turkish rules for TR).
4. **Mobile sideways scroll**: at 390 px the top nav is wider than the screen and pushes the page;
   nav scrolls inside its own row (or collapses), and no page is ever wider than the viewport.
   Check every screen at 390 px (Playwright, EN and TR).
5. **Deleted face boxes come back**: a box the user deleted reappears on the next detection
   (rotation, re-detect, person deletion). Remember rejected boxes per photo (in photo
   coordinates, surviving rotation) and drop new detections that overlap one (IoU, reuse
   `box_iou`). Needs a migration (0008 is reserved for this fix batch; m18/m19/m20 take 0009+ in merge order) or a column on an existing table; tests.

## Done when
- Each item has a focused test where logic changed (5: backend test; 2/3: bun test; 4: an e2e
  check that `document.documentElement.scrollWidth <= innerWidth` on every screen at 390 px).
- Gate green; screenshots at 390 and 1440 px of the touched screens checked by eye.
- CHANGELOG `[Unreleased]` → `### Fixed`; BACKLOG items removed.
