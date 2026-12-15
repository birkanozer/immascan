import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {api} from './api';

export type Candidate = {
  name: string;
  lat: number;
  lon: number;
  source: 'favourite' | 'geonames' | 'nominatim';
  source_ref: string | null;
  place_id: string | null;
};
export type NearestPlace = {
  item: Candidate | null;
  source: 'local' | 'nominatim' | null;
  offer_pack: string | null;
};
export type Favourite = {id: string; name: string; lat: number; lon: number; source: string; source_ref: string | null};
export type Job = {id: string; status: 'queued' | 'running' | 'done' | 'failed'; error: string | null};

/** Nearest known place within 25 km (installed pack first, then Nominatim reverse if `online`). */
export const fetchNearestPlace = (lat: number, lon: number, online: boolean): Promise<NearestPlace> =>
  api<NearestPlace>(`/places/nearest?lat=${encodeURIComponent(lat)}&lon=${encodeURIComponent(lon)}${online ? '&online=true' : ''}`);

/** Query options shared by `useGeocode` and imperative Enter-flush fetches so TanStack Query
 *  deduplicates and caches them under the same key. */
export const geocodeQuery = (q: string, online: boolean) => ({
  queryKey: ['geocode', q, online] as const,
  queryFn: () => api<{items: Candidate[]; failed: string[]}>(`/geocode?q=${encodeURIComponent(q)}${online ? '&online=true' : ''}`),
  staleTime: 60_000,
});

/** `online` adds Nominatim; only ever set it for an explicit search, never while typing. */
export const useGeocode = (q: string, online: boolean) =>
  useQuery({
    ...geocodeQuery(q, online),
    enabled: q.length >= 2,
  });

export const useGeoConfig = () => useQuery({queryKey: ['geoconfig'], queryFn: () => api<{nominatim_url: string; nominatim_enabled: boolean}>('/geo/config')});

export const useFavourites = () =>
  useQuery({queryKey: ['places'], queryFn: () => api<{items: Favourite[]}>('/places?limit=200')});

/** Run a mutation, then refetch the queries whose keys start with `invalidate`. */
export function useApi<V, R = unknown>(fn: (v: V) => Promise<R>, ...invalidate: string[]) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: () => Promise.all(invalidate.map((k) => qc.invalidateQueries({queryKey: [k]}))),
  });
}

/** Polls a background job until it is done or failed. */
export const useJob = (id: string | null) =>
  useQuery({
    queryKey: ['job', id],
    queryFn: () => api<Job>(`/jobs/${id}`),
    enabled: id !== null,
    refetchInterval: (q) => (q.state.data && ['done', 'failed'].includes(q.state.data.status) ? false : 1000),
  });
