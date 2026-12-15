'use client';
import {useTranslations} from 'next-intl';
import {useEffect, useState} from 'react';
import {Link} from '@/i18n/navigation';
import {useTileConfig} from '@/lib/maps';
import type {PhotoPlace} from '@/lib/meta';
import {mapPlaceName} from '@/lib/place-name';
import {MapView} from './map-view';

/** Pick a place on the map (click, drag the pin) or type the coordinates (keyboard route). */
export function MapPicker({value, onChange}: {value: PhotoPlace | null; onChange: (p: PhotoPlace) => void}) {
  const t = useTranslations('meta');
  // first time only: opening the map sends the viewed area to the online tile server
  const online = useTileConfig().data?.online;
  const [notice, setNotice] = useState(false);
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- reads localStorage, which the server render has not
    setNotice(localStorage.getItem('immascan.mapNoticeSeen') === null);
  }, []);
  // a named place keeps its name when the pin moves; a coordinates-only one follows the pin
  const set = (lat: number, lon: number) =>
    onChange({name: mapPlaceName(value?.name, lat, lon), lat, lon, place_id: null});
  const num = (v: string, min: number, max: number) => (v !== '' && Number(v) >= min && Number(v) <= max ? Number(v) : null);
  return (
    <div>
      {online && notice && (
        <p role="note" className="chip">
          {t('mapNotice')} <Link href="/settings/places#online">{t('mapNoticeSwitch')}</Link>{' '}
          <button
            type="button"
            className="btn"
            onClick={() => {
              localStorage.setItem('immascan.mapNoticeSeen', '1');
              setNotice(false);
            }}
          >
            {t('dismiss')}
          </button>
        </p>
      )}
      <MapView pin={value} onPin={(p) => set(p.lat, p.lon)} />
      <label>
        {t('latitude')}
        <input type="number" step="any" min={-90} max={90} value={value?.lat ?? ''} onChange={(e) => {
          const lat = num(e.target.value, -90, 90);
          if (lat !== null) set(lat, value?.lon ?? 0);
        }} />
      </label>
      <label>
        {t('longitude')}
        <input type="number" step="any" min={-180} max={180} value={value?.lon ?? ''} onChange={(e) => {
          const lon = num(e.target.value, -180, 180);
          if (lon !== null) set(value?.lat ?? 0, lon);
        }} />
      </label>
    </div>
  );
}
