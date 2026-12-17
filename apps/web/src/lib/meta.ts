import {api, batchIds} from './api';
import type {PhotoDate} from './dates';
import type {Printed} from './printed';

export type PhotoPlace = {name: string; lat: number; lon: number; place_id: string | null};
/** What `PATCH /api/photos[/{id}]` returns for one photo. */
export type PhotoMeta = {
  id: string;
  date: PhotoDate;
  place: PhotoPlace | null;
  description: string | null;
  date_missing: boolean;
  album_id: string; // 'default' for the Default album
  date_from_album: boolean; // the value came from the album's bulk date (or place)
  place_from_album: boolean;
  printed?: Printed | null; // text on the print's border, a hint (m30)
  printed_pending?: boolean; // the border is still to be read
};
export type MetaField = 'date' | 'place' | 'description';
/** Fields left out are unchanged; `place: null` clears the place; `*_from_album: true` clears the
 *  photo's own value and re-inherits that field from its album. */
export type MetaPatch = {
  date?: PhotoDate | null;
  place?: PhotoPlace | null;
  description?: string;
  date_from_album?: true;
  place_from_album?: true;
};

/** Drop the printed-text hint of one photo. */
export async function dismissPrinted(id: string): Promise<PhotoMeta> {
  return api<PhotoMeta>(`/photos/${id}`, 'PATCH', {printed_dismissed: true});
}

/** Apply `patch` to one photo (`PATCH /photos/{id}`) or several (`PATCH /photos`). */
export async function patchPhotosMeta(ids: string[], patch: MetaPatch): Promise<PhotoMeta[]> {
  return ids.length === 1
    ? [await api<PhotoMeta>(`/photos/${ids[0]}`, 'PATCH', patch)]
    : api<PhotoMeta[]>('/photos', 'PATCH', {...batchIds(ids), ...patch});
}
