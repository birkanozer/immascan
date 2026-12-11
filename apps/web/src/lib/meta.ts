import {useMutation} from '@tanstack/react-query';
import {api} from './api';
import type {PhotoDate} from './dates';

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
};
/** Fields left out are unchanged; `place: null` clears the place. */
export type MetaPatch = {date?: PhotoDate; place?: PhotoPlace | null; description?: string};

/** One photo, or the same patch applied to every id (batch). */
export const useSaveMeta = (ids: string[]) =>
  useMutation({
    mutationFn: async (patch: MetaPatch): Promise<PhotoMeta[]> =>
      ids.length === 1
        ? [await api<PhotoMeta>(`/photos/${ids[0]}`, 'PATCH', patch)]
        : api<PhotoMeta[]>('/photos', 'PATCH', {ids, ...patch}),
  });
