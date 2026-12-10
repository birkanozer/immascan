'use client';
import {useTranslations} from 'next-intl';
import {useEffect, useId, useState} from 'react';
import {errorCode, errorKey} from '@/lib/errors';
import {type Candidate, useApi, useGeoConfig, useGeocode} from '@/lib/geo';
import type {PhotoPlace} from '@/lib/meta';
import {api} from '@/lib/api';
import {MapPicker} from './map-picker';

/** Type a name, pick a candidate (favourites first), star it to keep it as a favourite. */
export function PlaceField({value, onChange}: {value: PhotoPlace | null; onChange: (p: PhotoPlace | null) => void}) {
  const t = useTranslations('meta');
  const te = useTranslations();
  const id = useId();
  const [typed, setTyped] = useState('');
  const [q, setQ] = useState('');
  const [onlineFor, setOnlineFor] = useState<string | null>(null); // text of an explicit online search
  const [origin, setOrigin] = useState<Pick<Candidate, 'source' | 'source_ref'> | null>(null);
  const [map, setMap] = useState(false);
  useEffect(() => {
    const h = setTimeout(() => setQ(typed.trim()), 300);
    return () => clearTimeout(h);
  }, [typed]);
  const nominatim = useGeoConfig().data?.nominatim_enabled === true;
  const found = useGeocode(q, onlineFor === q);
  const star = useApi(
    (p: PhotoPlace) =>
      api<{id: string}>('/places', 'POST', {
        name: p.name,
        lat: p.lat,
        lon: p.lon,
        ...(origin?.source === 'geonames' || origin?.source === 'nominatim' ? origin : {}),
      }).then((fav) => ({...p, place_id: fav.id})),
    'places',
  );
  const searchOnline = () => q.length >= 2 && setOnlineFor(q);
  const pick = (c: Candidate) => {
    setOrigin({source: c.source, source_ref: c.source_ref});
    onChange({name: c.name, lat: c.lat, lon: c.lon, place_id: c.place_id});
    setTyped('');
    setQ('');
  };

  const mapButton = (
    <button type="button" className="btn" aria-pressed={map} onClick={() => setMap(!map)}>
      <span aria-hidden="true">🗺</span> {t('map')}
    </button>
  );
  return (
    <div>
      {value ? (
        <div role="group" aria-label={t('place')}>
          <strong>{value.name}</strong>{' '}
          <small>
            {value.lat.toFixed(4)}, {value.lon.toFixed(4)}
          </small>{' '}
          {!value.place_id && (
            <button
              type="button"
              className="btn"
              aria-label={t('favourite')}
              disabled={star.isPending}
              onClick={() => star.mutate(value, {onSuccess: onChange})}
            >
              ★
            </button>
          )}
          {mapButton}
          <button type="button" className="btn" aria-label={t('clearPlace')} onClick={() => onChange(null)}>
            ×
          </button>
          {star.isError && <p role="alert">{te(errorKey(errorCode(star.error)))}</p>}
        </div>
      ) : (
        <>
          <label>
            {t('place')}
            <input
              value={typed}
              placeholder={t('placePlaceholder')}
              aria-controls={id}
              onChange={(e) => setTyped(e.target.value)}
              onKeyDown={(e) => {
                if (e.key !== 'Enter') return;
                e.preventDefault(); // Enter searches online, it must not save the panel
                setQ(typed.trim());
                if (nominatim) setOnlineFor(typed.trim());
              }}
            />
          </label>
          {nominatim && (
            <button type="button" className="btn" disabled={q.length < 2} onClick={searchOnline}>
              {t('searchOnline')}
            </button>
          )}
          {mapButton}
          <ul id={id} aria-label={t('placeResults')} className="candidates">
            {found.data?.items.map((c) => (
              <li key={`${c.source}-${c.source_ref ?? c.place_id ?? c.name}`}>
                <button type="button" className="btn" onClick={() => pick(c)}>
                  {c.source === 'favourite' ? '★ ' : ''}
                  {c.name}
                </button>
              </li>
            ))}
          </ul>
          {q.length >= 2 && found.isSuccess && found.data.items.length === 0 && <p>{t('noPlaces')}</p>}
          {found.data?.failed.includes('nominatim') && <p role="alert">{t('nominatimFailed')}</p>}
          {found.data?.items.some((c) => c.source === 'nominatim') && (
            <small>{t('osmCredit')}</small>
          )}
        </>
      )}
      {map && <MapPicker value={value} onChange={onChange} />}
    </div>
  );
}
