import {type ColourSettings, keepsTone, sameColour} from './colour';
import {ADVANCED_ORDER, effectiveAdvanced} from './look-diff';

/** "Show what changed" pairs the look shown now with the one shown before the latest change. A
 * look counts once it has rested LOOK_REST_MS (a dragged slider compares with where it started);
 * keys are `photoId:settings`, so another photo's looks never pair with this one's. */
export const LOOK_REST_MS = 400;

/** Alternate (auto-swap) timing: switches between the two sides every 2.5 s (fade is in CSS). */
export const ALTERNATE_MS = 2500;

export type AlternateSide = 'before' | 'after';

export const nextAlternateSide = (side: AlternateSide): AlternateSide => (side === 'before' ? 'after' : 'before');

/** True when pointer down -> up stayed within `maxPx` (a tap on the photo, not a drag). */
export const isTapGesture = (start: readonly [number, number], end: readonly [number, number], maxPx = 10): boolean =>
  Math.hypot(end[0] - start[0], end[1] - start[1]) <= maxPx;

export type PhotoGeometry = {
  rotation: number;
  deskew_deg?: number;
  rect?: Partial<{cx: number; cy: number; w: number; h: number; angle: number}>;
};

/** Geometry fingerprint of a photo: changes on rotation or crop/deskew edits so pinned A clears. */
export function photoGeometry(photo: PhotoGeometry): string {
  const r = photo.rect;
  if (
    r &&
    typeof r.cx === 'number' &&
    typeof r.cy === 'number' &&
    typeof r.w === 'number' &&
    typeof r.h === 'number' &&
    typeof r.angle === 'number'
  ) {
    return `${photo.rotation}:${r.cx},${r.cy},${r.w},${r.h},${r.angle}`;
  }
  return `${photo.rotation}:${photo.deskew_deg ?? 0}`;
}

/** Complete look identity key for "Before last change": includes enabled, preset, resolved tone,
 * local contrast (`clahe`), strength, and every active Advanced override (`clahe_clip` is inactive
 * without `clahe`; `balance` is inactive when tone is kept). */
export function lookKey(c: ColourSettings): string {
  if (!c.enabled) return 'off';
  const toneKept = keepsTone(c);
  return [
    c.preset,
    toneKept ? '1' : '0',
    c.clahe ? '1' : '0',
    c.strength,
    ...ADVANCED_ORDER.map((k) => effectiveAdvanced(c, k, toneKept) ?? ''),
  ].join(',');
}

/** Browser cache key for `POST /photos/{id}/colour/preview`: keeps raw `keep_tone` (`null` is
 * resolved by the server via `with_tone`) alongside `clahe`, `strength`, `preset`, and Advanced. */
export function previewLookKey(c: ColourSettings): string {
  if (!c.enabled) return 'off';
  return [
    c.preset,
    c.keep_tone === null ? 'default' : c.keep_tone ? '1' : '0',
    c.clahe ? '1' : '0',
    c.strength,
    ...ADVANCED_ORDER.map((k) => c.advanced[k] ?? ''),
  ].join(',');
}

/** True when a look produces the unmodified original pixels (null, disabled, or 0 % strength). */
export const isOriginalLook = (c: ColourSettings | null): boolean => !c || !c.enabled || c.strength === 0;

/** True when a look needs a server preview (`POST /photos/{id}/colour/preview`) because local
 * contrast (CLAHE) is active and cannot be represented by a global colour LUT. */
export const needsServerPreview = (c: ColourSettings | null): boolean =>
  Boolean(c?.enabled && c.clahe && c.strength > 0);

/** True when a look has a colour table to draw in the browser (enabled, strength > 0), with or
 * without local contrast (the table leaves it out). */
export const needsColourTable = (c: ColourSettings | null): boolean => Boolean(c?.enabled && c.strength > 0);

/** True when a look needs an in-browser colour LUT (enabled, strength > 0, no local contrast). */
export const needsLutPreview = (c: ColourSettings | null): boolean =>
  Boolean(c?.enabled && c.strength > 0 && !c.clahe);

export type Rested<T> = {key: string; look: T}[];

/** The rested looks after `look` (key `key`) rested: the last two, newest last. */
export const rest = <T>(r: Rested<T>, key: string, look: T): Rested<T> => (r.at(-1)?.key === key ? r : [...r.slice(-1), {key, look}]);

/** The server resolved `keep_tone` of the look keyed `from` (rested already: > LOOK_REST_MS ago) into
 * the look keyed `to`: the same edit, so it takes the place of the newest rested look instead of
 * becoming a step of its own ("Before last change", the +N chip). */
export const resolveRested = <T>(r: Rested<T>, from: string, to: string, look: T): Rested<T> =>
  from !== to && r.at(-1)?.key === from ? [...r.slice(0, -1), {key: to, look}] : r;

/** The look to compare the shown one (`shownKey`) with: the newest rested look of this photo that
 * differs from it; null when there is none (compare with the original). */
export const previousLook = <T>(r: Rested<T>, photoId: string, shownKey: string): T | null =>
  r.filter((x) => x.key !== shownKey && x.key.startsWith(`${photoId}:`)).at(-1)?.look ?? null;

/** What the left side of the Review compare view shows (the right side is always "now"). */
export const COMPARE_SOURCES = ['original', 'pinned', 'before'] as const;
export type CompareSource = (typeof COMPARE_SOURCES)[number];

/** A look pinned as side A for one photo and geometry (crop rect + rotation). */
export type PinnedLook<T> = {
  photoId: string;
  geometry: string;
  look: T;
};

/** Inputs needed to resolve what the left side of the compare view draws. */
export type CompareState<T> = {
  photoId: string;
  geometry: string;
  shownKey: string;
  rested: Rested<T>;
  pinned: PinnedLook<T> | null;
};

/** Resolved left side of the compare view: either the unedited original (`look: null`) or a look
 * from the pinned slot A or from before the last change. */
export type LeftSide<T> =
  | {kind: 'original'; look: null}
  | {kind: 'pinned'; look: T}
  | {kind: 'before'; look: T};

/** Pin `look` as side A for `(photoId, geometry)`, replacing any previous pin. */
export const pinLook = <T>(photoId: string, geometry: string, look: T): PinnedLook<T> => ({
  photoId,
  geometry,
  look,
});

/** The look as it is pinned: an unset tone (`null`, "the preset's own") written out, so A's colour
 * table never asks the server to resolve it again with whatever default holds by then. A stored
 * `null` was saved under the "preset" default (the server writes any other default into the photo),
 * so the preset's own is what the render shows. */
export const frozenLook = <C extends ColourSettings>(c: C): C => (c.keep_tone === null ? {...c, keep_tone: keepsTone(c)} : c);

/** A pin taken while its look was still being saved with an unset tone: the server's answer
 * (`saved`, the default written in) replaces it, so A keeps what the screen showed. */
export const resolvePin = <C extends ColourSettings>(pinned: PinnedLook<C> | null, photoId: string, sent: C, saved: C): PinnedLook<C> | null =>
  pinned && pinned.photoId === photoId && sent.keep_tone === null && sameColour(pinned.look, sent) ? {...pinned, look: frozenLook(saved)} : pinned;

/** Keep `pinned` only while the same photo and crop/rotation geometry are open; returns `null`
 * once either changes so switching photos or editing crop/rotation clears A. */
export const syncPin = <T>(pinned: PinnedLook<T> | null, photoId: string, geometry: string): PinnedLook<T> | null =>
  pinned && pinned.photoId === photoId && pinned.geometry === geometry ? pinned : null;

/** Resolve what the left side of the compare view draws for `source`. Falls back to `'original'`
 * when `'pinned'` has no valid pin for the current photo/geometry or `'before'` has no previous look. */
export function leftSide<T>(source: CompareSource, state: CompareState<T>): LeftSide<T> {
  if (source === 'pinned') {
    const pin = syncPin(state.pinned, state.photoId, state.geometry);
    if (pin) return {kind: 'pinned', look: pin.look};
  } else if (source === 'before') {
    const prev = previousLook(state.rested, state.photoId, state.shownKey);
    if (prev !== null) return {kind: 'before', look: prev};
  }
  return {kind: 'original', look: null};
}

/** Synchronize the selected compare source after a photo switch or pin clear: switching photos
 * always resets to `'original'` (preventing `'before'` from leaking onto the next photo's first
 * edit), and clearing Pinned A resets `'pinned'` to `'original'`. */
export function syncCompareSource(
  source: CompareSource,
  prevPhotoId: string | null,
  nextPhotoId: string | null,
  hasPin: boolean,
): CompareSource {
  if (prevPhotoId !== nextPhotoId) return 'original';
  if (source === 'pinned' && !hasPin) return 'original';
  return source;
}

/** Keep a debounced preview/LUT target only while it is actively needed for the same photo and
 * geometry; clears immediately when turned off so re-enabling on another look never flashes stale data. */
export function syncPreviewTarget<T extends {id: string; geometry: string}>(
  target: T | null,
  photoId: string | undefined,
  geometry: string | null,
  needed: boolean,
): T | null {
  if (!needed || !photoId || !geometry || !target || target.id !== photoId || target.geometry !== geometry) return null;
  return target;
}

/** Whether a preview/LUT query should keep its previous cached result as placeholderData while a
 * new look loads: only while active, for the same photo and geometry, and not after a cleared target. */
export function keepPlaceholder(
  active: boolean,
  prevKey: readonly unknown[] | undefined,
  photoId: string | undefined,
  geometry: string | null,
): boolean {
  return Boolean(active && photoId && geometry && prevKey && prevKey[1] === photoId && prevKey[2] === geometry && prevKey[3] != null);
}

/** Count of in-flight geometry mutations (e.g. optimistic rotations) per photo id. */
export type PendingGeometry = Readonly<Record<string, number>>;

export function markGeometryPending(pending: PendingGeometry, photoId: string): Record<string, number> {
  return {...pending, [photoId]: (pending[photoId] ?? 0) + 1};
}

export function clearGeometryPending(pending: PendingGeometry, photoId: string): Record<string, number> {
  const n = (pending[photoId] ?? 0) - 1;
  if (n > 0) return {...pending, [photoId]: n};
  if (!(photoId in pending)) return {...pending};
  const next = {...pending};
  delete next[photoId];
  return next;
}

/** Geometry key safe to use for server-rendered previews: `null` while an optimistic rotation for
 * this photo has not yet been confirmed by the server, preventing stale-orientation cache poisoning. */
export function confirmedGeometry(
  photoId: string | undefined,
  geometry: string,
  pending: PendingGeometry,
): string | null {
  if (!photoId || !geometry || (pending[photoId] ?? 0) > 0) return null;
  return geometry;
}

/** One side of the diff map: original/LUT look, a server preview image (CLAHE), or a failed fetch. */
export type DiffSide<L> =
  | {kind: 'lut'; lut: L | null; strength: number}
  | {kind: 'image'; src: string}
  | {kind: 'failed'};

export const ORIGINAL_DIFF: DiffSide<never> = {kind: 'lut', lut: null, strength: 0};
export const FAILED_DIFF: DiffSide<never> = {kind: 'failed'};

/** Resolve one side of "Show what changed": original when off/0 %, server preview image when CLAHE
 * is active, LUT when colour-only, `null` while loading, or `FAILED_DIFF` when its query failed. */
export function resolveDiffSide<L>(
  look: ColourSettings | null,
  preview: {data?: string; isError: boolean},
  lut: {data?: L; isError: boolean},
): DiffSide<L> | null {
  if (isOriginalLook(look)) return ORIGINAL_DIFF;
  if (needsServerPreview(look)) {
    if (preview.data) return {kind: 'image', src: preview.data};
    return preview.isError ? FAILED_DIFF : null;
  }
  if (lut.data !== undefined) return {kind: 'lut', lut: lut.data, strength: look!.strength / 100};
  return lut.isError ? FAILED_DIFF : null;
}

export type PopoverState = {source: CompareSource | null; pinned: boolean; hovered: boolean};

/** Toggle the `+N` diff popover on click: unpinning clears `hovered` too so clicking while the
 * mouse stays over the chip closes the popover immediately. */
export const togglePopoverPin = (s: PopoverState): PopoverState =>
  s.pinned ? {...s, pinned: false, hovered: false} : {...s, pinned: true};

export const closePopover = (s: PopoverState): PopoverState =>
  s.pinned || s.hovered ? {...s, pinned: false, hovered: false} : s;

/** Escape closes an open `+N` popover; it stops there (not reaching the page's own Escape, which
 * clears a multi-select) only when the popover was opened by a click or holds the focus, never
 * when a passing mouse opened it. */
export const popoverOwnsEscape = (s: PopoverState, focusInside: boolean): boolean => s.pinned || focusInside;

export const PREVIEW_CACHE_MAX = 8;

/** Oldest inactive cache entries to evict so at most `max` entries remain in memory. */
export function staleCacheEntries<T extends {updatedAt: number}>(entries: readonly T[], max = PREVIEW_CACHE_MAX): T[] {
  if (entries.length <= max) return [];
  return [...entries].sort((a, b) => a.updatedAt - b.updatedAt).slice(0, entries.length - max);
}
