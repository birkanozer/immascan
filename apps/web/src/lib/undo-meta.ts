import type {MetaField, MetaPatch, PhotoMeta, PhotoPlace} from './meta';

/** What the server knows of a disc photo beside its values: whether the user had decided on the
 *  date (place) the file came with, and whether these are still offered. An edit that is undone is
 *  no decision, so this goes back with the old value. */
type Answers = {date_settled?: boolean; place_settled?: boolean; hint_open?: boolean};
type UndoPatch = MetaPatch & Answers;

/** Capture each photo's current value of `field` before a single or batch write, so Undo can
 *  restore every photo to its own previous value (or re-inherit from its album when it had
 *  no own value before). 'original': before Apply or Dismiss of what a disc photo's file says. */
export function snapshot(photos: (PhotoMeta & Answers)[], field: MetaField | 'original'): Record<string, UndoPatch> {
  const out: Record<string, UndoPatch> = {};
  for (const p of photos) {
    const patch: UndoPatch = (out[p.id] = {});
    if (field === 'place' || field === 'original') {
      patch.place = p.place && !p.place_from_album ? {...p.place} : null;
      if (p.place_from_album) patch.place_from_album = true;
      if (p.place_settled !== undefined) patch.place_settled = p.place_settled;
    }
    if (field === 'date' || field === 'original') {
      patch.date = p.date_from_album ? null : {...p.date};
      if (p.date_from_album) patch.date_from_album = true;
      if (p.date_settled !== undefined) patch.date_settled = p.date_settled;
    }
    if (field === 'original' && p.hint_open !== undefined) patch.hint_open = p.hint_open;
    if (field === 'description') patch.description = p.description ?? '';
  }
  return out;
}

/** Expand a snapshot into per-photo patches to revert an edit (single or batch). */
export function revertPatches(snap: Record<string, UndoPatch>): {id: string; patch: UndoPatch}[] {
  return Object.entries(snap).map(([id, patch]) => ({id, patch}));
}

export type CoordPair =
  | {kind: 'empty'}
  | {kind: 'invalid'; field: 'lat' | 'lon'}
  | {kind: 'valid'; lat: number; lon: number};

function parseCoordValue(raw: string, min: number, max: number): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  return Number.isFinite(n) && n >= min && n <= max ? n : null;
}

/** Validate a pair of latitude/longitude input strings. */
export function parseCoordPair(latRaw: string, lonRaw: string): CoordPair {
  if (!latRaw.trim() && !lonRaw.trim()) return {kind: 'empty'};
  const lat = parseCoordValue(latRaw, -90, 90);
  if (lat === null) return {kind: 'invalid', field: 'lat'};
  const lon = parseCoordValue(lonRaw, -180, 180);
  if (lon === null) return {kind: 'invalid', field: 'lon'};
  return {kind: 'valid', lat, lon};
}

/** Create a favourite and attach it to the photo ids captured when ★ was clicked so the
 *  favourite never lands on a later photo. */
export async function runStarSave({
  place,
  targetIds,
  createFavourite,
  onPick,
}: {
  place: PhotoPlace;
  targetIds: string[];
  createFavourite: (place: PhotoPlace) => Promise<{id: string}>;
  onPick: (place: PhotoPlace, ids: string[]) => void;
}): Promise<boolean> {
  const capturedIds = [...targetIds];
  const capturedPlace = {...place};
  try {
    const fav = await createFavourite(capturedPlace);
    onPick({...capturedPlace, place_id: fav.id}, capturedIds);
    return true;
  } catch {
    return false;
  }
}
