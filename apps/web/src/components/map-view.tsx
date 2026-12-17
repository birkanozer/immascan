'use client';
import 'maplibre-gl/dist/maplibre-gl.css';
import type {Map as MapLibreMap, Marker} from 'maplibre-gl';
import {useLocale, useTranslations} from 'next-intl';
import {useEffect, useRef, useState} from 'react';
import {clampBbox, pickSource, ONLINE_STYLE, regionStyle, type Bbox} from '@/lib/map-style';
import {useRegions, useTileConfig} from '@/lib/maps';

type Pin = {lat: number; lon: number};
export type MapMarker = {
  id: string;
  name: string;
  lat: number;
  lon: number;
  favourite?: boolean;
};

let protocolAdded = false; // one-time setup: addProtocol twice would throw

/** The map: online tiles, or a downloaded offline region. Click or drag the pin to set `pin`;
 *  optional `markers` show search candidates that can be highlighted or clicked via `onPick`. */
export function MapView({
  pin,
  onPin,
  onMapClick,
  onPinDrag,
  onView,
  markers,
  activeMarkerId,
  onPick,
  fitMarkers = false,
  className,
}: {
  pin?: Pin | null;
  onPin?: (p: Pin) => void;
  onMapClick?: (p: Pin) => void;
  onPinDrag?: (p: Pin) => void;
  onView?: (b: Bbox) => void;
  markers?: MapMarker[];
  activeMarkerId?: string | null;
  onPick?: (id: string) => void;
  fitMarkers?: boolean;
  className?: string;
}) {
  const t = useTranslations('maps');
  const locale = useLocale();
  const config = useTileConfig();
  const regions = useRegions();
  const box = useRef<HTMLDivElement>(null);
  const map = useRef<MapLibreMap | null>(null);
  const maplibreRef = useRef<typeof import('maplibre-gl') | null>(null);
  const marker = useRef<Marker | null>(null);
  const resultMarkers = useRef<Map<string, {marker: Marker; el: HTMLButtonElement; data: MapMarker}>>(new Map());
  const draggedPin = useRef<Pin | null>(null);
  const [mapReady, setMapReady] = useState(0);
  const cb = useRef({pin, onPin, onMapClick, onPinDrag, onView, onPick});
  useEffect(() => {
    cb.current = {pin, onPin, onMapClick, onPinDrag, onView, onPick}; // latest props for the map's event handlers
  });
  const ready = config.isSuccess && regions.isSuccess;
  const source = ready ? pickSource(config.data.online, regions.data.items, pin) : null;
  const sourceKey = source && (source.kind === 'online' ? 'online' : source.region.id);

  useEffect(() => {
    if (!source || !box.current) return;
    let dead = false;
    const el = box.current;
    const markersMap = resultMarkers.current;
    void (async () => {
      const [maplibre, {Protocol}] = await Promise.all([import('maplibre-gl'), import('pmtiles')]);
      if (dead) return;
      maplibreRef.current = maplibre;
      if (!protocolAdded) {
        maplibre.addProtocol('pmtiles', new Protocol().tile);
        // the bundler does not emit MapLibre's worker by itself; this makes it an asset
        maplibre.setWorkerUrl(new URL('maplibre-gl/dist/maplibre-gl-worker.mjs', import.meta.url).href);
        protocolAdded = true;
      }
      const at = cb.current.pin;
      const m = new maplibre.Map({
        container: el,
        style: source.kind === 'online' ? ONLINE_STYLE : regionStyle(source.region, location.origin, locale),
        center: at
          ? [at.lon, at.lat]
          : source.kind === 'region'
            ? [(source.region.bbox[0] + source.region.bbox[2]) / 2, (source.region.bbox[1] + source.region.bbox[3]) / 2]
            : [20, 30],
        zoom: at ? 9 : source.kind === 'region' ? 5 : 2,
        attributionControl: {compact: false},
      });
      m.addControl(new maplibre.NavigationControl({showCompass: false}), 'top-right');
      const mk = new maplibre.Marker({draggable: true, color: '#a9562a'});
      if (at) mk.setLngLat([at.lon, at.lat]).addTo(m);
      mk.on('dragend', () => {
        const p = mk.getLngLat();
        const pt = {lat: p.lat, lon: p.lng};
        draggedPin.current = pt;
        (cb.current.onPinDrag ?? cb.current.onPin)?.(pt);
      });
      m.on('click', (e: {lngLat: {lat: number; lng: number}}) => {
        (cb.current.onMapClick ?? cb.current.onPin)?.({lat: e.lngLat.lat, lon: e.lngLat.lng});
      });
      const reportView = () => {
        const b = m.getBounds();
        cb.current.onView?.(clampBbox([b.getWest(), b.getSouth(), b.getEast(), b.getNorth()]));
      };
      m.on('load', reportView); // "Use visible area" works before the map has been moved
      m.on('moveend', reportView);
      map.current = m;
      marker.current = mk;
      setMapReady((n) => n + 1);
    })();
    return () => {
      dead = true;
      for (const entry of markersMap.values()) entry.marker.remove();
      markersMap.clear();
      map.current?.remove();
      map.current = marker.current = null;
    };
    // the map is rebuilt only when the tile source changes; pin and callbacks go through refs
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sourceKey]);

  // Sync the selected photo's draggable pin
  useEffect(() => {
    const m = map.current;
    const mk = marker.current;
    if (!m || !mk) return;
    if (!pin) {
      mk.remove();
      return;
    }
    mk.setLngLat([pin.lon, pin.lat]).addTo(m);
    const wasDragged =
      draggedPin.current &&
      Math.abs(draggedPin.current.lat - pin.lat) < 1e-6 &&
      Math.abs(draggedPin.current.lon - pin.lon) < 1e-6;
    draggedPin.current = null;
    if (!wasDragged) {
      m.easeTo({center: [pin.lon, pin.lat], zoom: Math.max(m.getZoom(), 9), duration: 250});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pin?.lat, pin?.lon, mapReady]);

  // Sync search result markers on the map
  useEffect(() => {
    const m = map.current;
    const maplibre = maplibreRef.current;
    const markersMap = resultMarkers.current;
    for (const entry of markersMap.values()) entry.marker.remove();
    markersMap.clear();
    if (!m || !maplibre || !markers || markers.length === 0) return;

    for (const item of markers) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.tabIndex = -1;
      btn.className = item.favourite ? 'map-result-marker is-fav' : 'map-result-marker';
      btn.title = item.name;
      btn.setAttribute('aria-label', item.name);
      btn.textContent = item.favourite ? '★' : '';
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        cb.current.onPick?.(item.id);
      });
      const mk = new maplibre.Marker({element: btn, anchor: 'center'}).setLngLat([item.lon, item.lat]).addTo(m);
      markersMap.set(item.id, {marker: mk, el: btn, data: item});
    }

    if (fitMarkers) {
      if (markers.length === 1) {
        m.easeTo({center: [markers[0].lon, markers[0].lat], zoom: Math.max(m.getZoom(), 9), duration: 250});
      } else {
        let minLon = Infinity;
        let maxLon = -Infinity;
        let minLat = Infinity;
        let maxLat = -Infinity;
        for (const item of markers) {
          if (item.lon < minLon) minLon = item.lon;
          if (item.lon > maxLon) maxLon = item.lon;
          if (item.lat < minLat) minLat = item.lat;
          if (item.lat > maxLat) maxLat = item.lat;
        }
        if (maxLon - minLon < 1e-4 && maxLat - minLat < 1e-4) {
          m.easeTo({center: [minLon, minLat], zoom: Math.max(m.getZoom(), 9), duration: 250});
        } else {
          m.fitBounds(
            [
              [minLon, minLat],
              [maxLon, maxLat],
            ],
            {padding: 36, maxZoom: 11, duration: 250},
          );
        }
      }
    }
  }, [markers, fitMarkers, mapReady]);

  // Highlight and pan to the active result marker (e.g. keyboard arrow navigation in listbox)
  useEffect(() => {
    const m = map.current;
    const markersMap = resultMarkers.current;
    for (const [id, entry] of markersMap.entries()) {
      const isActive = id === activeMarkerId;
      entry.el.classList.toggle('is-active', isActive);
      entry.marker.getElement().style.zIndex = isActive ? '2' : '1';
      if (isActive && m) {
        m.easeTo({center: [entry.data.lon, entry.data.lat], zoom: Math.max(m.getZoom(), 9), duration: 250});
      }
    }
  }, [activeMarkerId, markers, mapReady]);

  if (!ready) return <p aria-busy="true">{t('loading')}</p>;
  if (!source) return <p>{t('noSource')}</p>;
  return <div ref={box} className={className ? `map ${className}` : 'map'} role="application" aria-label={t('map')} />;
}
