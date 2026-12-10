'use client';
import 'maplibre-gl/dist/maplibre-gl.css';
import type {Map as MapLibreMap, Marker} from 'maplibre-gl';
import {useTranslations} from 'next-intl';
import {useEffect, useRef} from 'react';
import {clampBbox, pickSource, ONLINE_STYLE, regionStyle, type Bbox} from '@/lib/map-style';
import {useRegions, useTileConfig} from '@/lib/maps';

type Pin = {lat: number; lon: number};
let protocolAdded = false; // one-time setup: addProtocol twice would throw

/** The map: online tiles, or a downloaded offline region. Click or drag the pin to set `pin`. */
export function MapView({pin, onPin, onView}: {pin?: Pin | null; onPin?: (p: Pin) => void; onView?: (b: Bbox) => void}) {
  const t = useTranslations('maps');
  const config = useTileConfig();
  const regions = useRegions();
  const box = useRef<HTMLDivElement>(null);
  const map = useRef<MapLibreMap | null>(null);
  const marker = useRef<Marker | null>(null);
  const cb = useRef({pin, onPin, onView});
  useEffect(() => {
    cb.current = {pin, onPin, onView}; // latest props for the map's event handlers
  });
  const ready = config.isSuccess && regions.isSuccess;
  const source = ready ? pickSource(config.data.online, regions.data.items, pin) : null;
  const sourceKey = source && (source.kind === 'online' ? 'online' : source.region.id);

  useEffect(() => {
    if (!source || !box.current) return;
    let dead = false;
    const el = box.current;
    void (async () => {
      const [maplibre, {Protocol}] = await Promise.all([import('maplibre-gl'), import('pmtiles')]);
      if (dead) return;
      if (!protocolAdded) {
        maplibre.addProtocol('pmtiles', new Protocol().tile);
        // the bundler does not emit MapLibre's worker by itself; this makes it an asset
        maplibre.setWorkerUrl(new URL('maplibre-gl/dist/maplibre-gl-worker.mjs', import.meta.url).href);
        protocolAdded = true;
      }
      const at = cb.current.pin;
      const m = new maplibre.Map({
        container: el,
        style: source.kind === 'online' ? ONLINE_STYLE : regionStyle(source.region, location.origin),
        center: at ? [at.lon, at.lat] : source.kind === 'region' ? [(source.region.bbox[0] + source.region.bbox[2]) / 2, (source.region.bbox[1] + source.region.bbox[3]) / 2] : [20, 30],
        zoom: at ? 9 : source.kind === 'region' ? 5 : 2,
        attributionControl: {compact: false},
      });
      m.addControl(new maplibre.NavigationControl({showCompass: false}), 'top-right');
      const mk = new maplibre.Marker({draggable: true, color: '#a9562a'});
      if (at) mk.setLngLat([at.lon, at.lat]).addTo(m);
      mk.on('dragend', () => {
        const p = mk.getLngLat();
        cb.current.onPin?.({lat: p.lat, lon: p.lng});
      });
      m.on('click', (e: {lngLat: {lat: number; lng: number}}) => cb.current.onPin?.({lat: e.lngLat.lat, lon: e.lngLat.lng}));
      const reportView = () => {
        const b = m.getBounds();
        cb.current.onView?.(clampBbox([b.getWest(), b.getSouth(), b.getEast(), b.getNorth()]));
      };
      m.on('load', reportView); // "Use visible area" works before the map has been moved
      m.on('moveend', reportView);
      map.current = m;
      marker.current = mk;
    })();
    return () => {
      dead = true;
      map.current?.remove();
      map.current = marker.current = null;
    };
    // the map is rebuilt only when the tile source changes; pin and callbacks go through refs
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sourceKey]);

  useEffect(() => {
    if (!pin || !map.current || !marker.current) return;
    marker.current.setLngLat([pin.lon, pin.lat]).addTo(map.current);
  }, [pin?.lat, pin?.lon]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!ready) return <p aria-busy="true">{t('loading')}</p>;
  if (!source) return <p>{t('noSource')}</p>;
  return <div ref={box} className="map" role="application" aria-label={t('map')} />;
}
