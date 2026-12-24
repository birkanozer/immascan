import {looking, type Video} from './video';

/**
 * Compute the next multi-select list after clicking a filmstrip thumbnail.
 * Plain click picks only `clicked`; Ctrl toggles `clicked` in/out; Shift selects the
 * range between `anchor` and `clicked` in `ids` order (falling back to `[clicked]` when
 * `anchor` is absent). Results stay in `ids` order without duplicates.
 */
export function nextSelection(
  prev: string[],
  ids: string[],
  clicked: string,
  mods: {shift: boolean; ctrl: boolean},
  anchor: string | null,
): string[] {
  if (mods.shift) {
    const a = anchor ? ids.indexOf(anchor) : -1;
    const b = ids.indexOf(clicked);
    if (a < 0 || b < 0) return [clicked];
    const [lo, hi] = a <= b ? [a, b] : [b, a];
    const range = ids.slice(lo, hi + 1);
    if (!mods.ctrl) return range;
    const set = new Set([...prev, ...range]);
    return ids.filter((id) => set.has(id));
  }
  if (mods.ctrl) {
    const set = new Set(prev);
    if (set.has(clicked)) set.delete(clicked);
    else set.add(clicked);
    return ids.filter((id) => set.has(id));
  }
  return [clicked];
}

/**
 * Determine which photo id should remain open after marking one or more photos ready (or back to review).
 * Keeps `currentId` when it was not among the removed photos; otherwise opens the nearest surviving
 * photo (preferring the next one in order, falling back to the previous one), or `null` if none remain.
 */
export function nextPhotoAfterReady(ids: string[], removed: string[], currentId: string | null): string | null {
  const gone = new Set(removed);
  if (currentId && !gone.has(currentId) && ids.includes(currentId)) return currentId;
  const curIdx = currentId ? ids.indexOf(currentId) : 0;
  for (let k = Math.max(0, curIdx); k < ids.length; k++) {
    if (!gone.has(ids[k])) return ids[k];
  }
  for (let k = Math.min(ids.length - 1, curIdx - 1); k >= 0; k--) {
    if (!gone.has(ids[k])) return ids[k];
  }
  return null;
}

/**
 * Whether Details and Ready should act on `selected` (any non-empty selection, including
 * a batch of 1 in phone select mode) instead of the currently open photo.
 */
export function isBatchSelection(selected: string[]): boolean {
  return selected.length > 0;
}

export type ClickOutcome =
  | {kind: 'open'; id: string; anchor: string}
  | {kind: 'select'; ids: string[]; anchor: string | null};

/**
 * Decide whether clicking a filmstrip thumbnail opens a photo or updates the selection.
 * In phone select mode every click updates `selected` (including 0 or 1 item); outside select mode,
 * Shift/Ctrl-click builds a selection of 2+ and drops back to single-photo view below 2.
 */
export function resolveFilmstripClick({
  ids,
  current,
  selected,
  clicked,
  mods,
  anchor,
  selectMode,
}: {
  ids: string[];
  current: string;
  selected: string[];
  clicked: string;
  mods: {shift: boolean; ctrl: boolean};
  anchor: string | null;
  selectMode: boolean;
}): ClickOutcome {
  const effectiveAnchor = anchor && ids.includes(anchor) ? anchor : current;
  const nextAnchor = mods.shift ? anchor : clicked;

  if (selectMode) {
    const next = nextSelection(selected, ids, clicked, {shift: mods.shift, ctrl: !mods.shift}, effectiveAnchor);
    return {kind: 'select', ids: next, anchor: nextAnchor};
  }

  if (mods.shift || mods.ctrl) {
    const base = selected.length > 0 ? selected : current ? [current] : [];
    const next = nextSelection(base, ids, clicked, mods, effectiveAnchor);
    if (next.length <= 1) {
      if (next[0] && next[0] !== current) return {kind: 'open', id: next[0], anchor: next[0]};
      return {kind: 'select', ids: [], anchor: nextAnchor};
    }
    return {kind: 'select', ids: next, anchor: nextAnchor};
  }

  if (clicked !== current) return {kind: 'open', id: clicked, anchor: clicked};
  return {kind: 'select', ids: [], anchor: clicked};
}

type Work = {rendered: boolean; dust: {enabled: boolean; mask: boolean}; printed_pending?: boolean; video?: Video | null};
/** A job still works on the photo: its render, dust mask or border text is to come. */
export const photoPending = (p: Work): boolean => !p.rendered || (p.dust.enabled && !p.dust.mask) || Boolean(p.printed_pending);

/** How often Review polls its photo list while a render, dust mask or border text is pending, for `windowMs`
 * after the last change: every second per 500 photos (the list loads whole, one request per 500,
 * so the API sees about one request a second whatever the size); never while a rotation is saving
 * (an answer from before the PATCH would undo the optimistic turn, and previews would be cached
 * under the old geometry). A tenth as often while only videos are looked through, which takes minutes:
 * for their length and a better picture. */
export function reviewPollMs(
  items: readonly Work[] | undefined,
  rotating: boolean,
  sinceMs: number,
  windowMs: number,
): number | false {
  if (rotating || sinceMs >= windowMs) return false;
  const every = 1000 * Math.max(1, Math.ceil((items?.length ?? 0) / 500));
  return items?.some(photoPending) ? every : items?.some((p) => looking(p.video)) ? 10 * every : false;
}
