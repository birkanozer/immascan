import type {MetaField, MetaPatch, PhotoMeta, PhotoPlace} from './meta';

/** Capture each photo's current value of `field` before a single or batch write, so Undo can
 *  restore every photo to its own previous value (or re-inherit from its album when it had
 *  no own value before). */
export function snapshot(photos: PhotoMeta[], field: MetaField): Record<string, MetaPatch> {
  const out: Record<string, MetaPatch> = {};
  for (const p of photos) {
    if (field === 'place') {
      out[p.id] = p.place_from_album
        ? {place: null, place_from_album: true}
        : {place: p.place ? {...p.place} : null};
    } else if (field === 'date') {
      out[p.id] = p.date_from_album
        ? {date: null, date_from_album: true}
        : {date: {...p.date}};
    } else {
      out[p.id] = {description: p.description ?? ''};
    }
  }
  return out;
}

/** Expand a snapshot into per-photo patches to revert an edit (single or batch). */
export function revertPatches(snap: Record<string, MetaPatch>): {id: string; patch: MetaPatch}[] {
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
