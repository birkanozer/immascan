import {layers, namedFlavor} from '@protomaps/basemaps';
import type {StyleSpecification} from 'maplibre-gl';

// OpenFreeMap needs no key and its policy allows apps; the style carries the OSM attribution.
export const ONLINE_STYLE = 'https://tiles.openfreemap.org/styles/liberty';

export type Bbox = [number, number, number, number]; // west, south, east, north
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

// shortcut: the offline style has no labels, they need glyph files served by us (Protomaps'
// basemaps-assets); add them and drop the filter when offline names are wanted.
export function regionStyle(region: Region, origin: string): StyleSpecification {
  return {
    version: 8,
    sources: {
      protomaps: {type: 'vector', url: `pmtiles://${origin}/tiles/${region.id}.pmtiles`, attribution: '© OpenStreetMap contributors'},
    },
    layers: layers('protomaps', namedFlavor('light')).filter((l) => l.type !== 'symbol'),
  };
}
