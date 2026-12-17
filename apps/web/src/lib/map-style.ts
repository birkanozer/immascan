import {layers, namedFlavor} from '@protomaps/basemaps';
import type {LayerSpecification, StyleSpecification} from 'maplibre-gl';

// OpenFreeMap needs no key and its policy allows apps; the style carries the OSM attribution.
export const ONLINE_STYLE = 'https://tiles.openfreemap.org/styles/liberty';

export type Bbox = [number, number, number, number]; // west, south, east, north
/** The visible map area as an extract box the API accepts: a zoomed-out map reports longitudes past
 * ±180 and latitudes past the Web Mercator limit, which the API refuses. */
export const MAX_LAT = 85.0511;
export function clampBbox([w, s, e, n]: Bbox): Bbox {
  const lon = (v: number) => Math.min(180, Math.max(-180, v));
  const lat = (v: number) => Math.min(MAX_LAT, Math.max(-MAX_LAT, v));
  return [lon(w), lat(s), lon(e), lat(n)];
}

export type Region = {id: string; name: string; bbox: Bbox; bytes: number; downloaded_at: string};
export type TileConfig = {online: boolean; source_url: string | null};
export type Source = {kind: 'online'} | {kind: 'region'; region: Region};

const contains = (b: Bbox, at: {lat: number; lon: number}) => at.lon >= b[0] && at.lon <= b[2] && at.lat >= b[1] && at.lat <= b[3];

/** Online tiles when enabled, else the region around `at` (or the newest one); null = no map. */
export function pickSource(online: boolean, regions: Region[], at?: {lat: number; lon: number} | null): Source | null {
  if (online) return {kind: 'online'};
  const region = (at && regions.find((r) => contains(r.bbox, at))) || regions.at(-1);
  return region ? {kind: 'region', region} : null;
}

/** The offline style: the region's vector tiles with its names, house and route numbers in `lang`.
 * Without a `glyphs` URL MapLibre draws the labels with the browser's own fonts, so nothing is
 * downloaded and every script shows. No sprite is served: icons (town dots, road shields) are
 * dropped and icon-only layers (one-way arrows) go. */
export function regionStyle(region: Region, origin: string, lang: string): StyleSpecification {
  return {
    version: 8,
    sources: {
      protomaps: {type: 'vector', url: `pmtiles://${origin}/tiles/${region.id}.pmtiles`, attribution: '© OpenStreetMap contributors'},
    },
    layers: layers('protomaps', namedFlavor('light'), {lang}).flatMap((l): LayerSpecification[] => {
      if (l.type !== 'symbol') return [l];
      if (!l.layout?.['text-field']) return [];
      const {'icon-image': _icon, ...layout} = l.layout;
      return [{...l, layout}];
    }),
  };
}
