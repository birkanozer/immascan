'use client';
import {type UseQueryResult, useQuery} from '@tanstack/react-query';
import {useLocale, useTranslations} from 'next-intl';
import {useEffect, useId, useRef, useState} from 'react';
import {DownloadRow, useDownloadJobs} from '@/components/download-row';
import {MapView} from '@/components/map-view';
import {SettingsNav} from '@/components/settings-nav';
import {api} from '@/lib/api';
import {byLabel, countryList, countryOf, nameAfterPick, roundBox} from '@/lib/countries';
import {
  type DownloadJob,
  formatMb,
  jobTotalBytes,
  packId,
  regionName,
  regionZoom,
} from '@/lib/downloads';
import {errorCode, errorKey} from '@/lib/errors';
import {type Favourite, useApi, useFavourites, useGeoConfig} from '@/lib/geo';
import type {Bbox, Region} from '@/lib/map-style';
import {useRegions, useTileConfig} from '@/lib/maps';
import {jobActive} from '@/lib/scan';
import {Help} from '@/components/help';

type Packs = {available: string[]; installed: {id: string; rows: number; downloaded_at: string}[]};

function Err({error}: {error: unknown}) {
  const t = useTranslations();
  return error ? <p role="alert">{t(errorKey(errorCode(error)))}</p> : null;
}

function GeoPacks({
  packs,
  downloads,
}: {
  packs: UseQueryResult<Packs>;
  downloads: ReturnType<typeof useDownloadJobs>;
}) {
  const t = useTranslations('settings.places');
  const locale = useLocale();
  const [pack, setPack] = useState('cities15000');
  const activePacks = new Set(downloads.rows.filter((j) => jobActive(j.status)).map(packId));
  const start = useApi(
    (p: string) => api<DownloadJob>(`/geo/packs/${p}`, 'POST').then((j) => downloads.track(j)),
    'packs',
  );
  const remove = useApi((p: string) => api(`/geo/packs/${p}`, 'DELETE'), 'packs');
  const label = (id: string) =>
    id.startsWith('cities')
      ? t('cities', {n: id.slice(6)})
      : (new Intl.DisplayNames(locale, {type: 'region'}).of(id) ?? id);
  return (
    <section aria-labelledby="packs-h">
      <h2 id="packs-h">{t('packs')}</h2>
      <p>{t('packsHelp')}</p>
      <ul>
        {packs.data?.installed.map((p) => (
          <li key={p.id}>
            {label(p.id)} ({t('rows', {n: p.rows})}){' '}
            <button type="button" className="btn" disabled={remove.isPending} onClick={() => remove.mutate(p.id)}>
              {t('delete')}
            </button>
          </li>
        ))}
      </ul>
      <label>
        {t('pack')}
        <select value={pack} onChange={(e) => setPack(e.target.value)}>
          {packs.data &&
            byLabel(packs.data.available, label, locale).map((id) => (
              <option key={id} value={id}>
                {label(id)}
              </option>
            ))}
        </select>
      </label>
      <button
        type="button"
        className="btn"
        disabled={start.isPending || activePacks.has(pack)}
        onClick={() => start.mutate(pack)}
      >
        {activePacks.has(pack) ? t('downloading') : t('download')}
      </button>
      {downloads.rows.length > 0 && (
        <ul className="downloads" aria-label={t('packDownloads')}>
          {downloads.rows.map((j) => (
            <DownloadRow
              key={j.id}
              job={j}
              label={label(packId(j))}
              cancelling={downloads.cancel.isPending && downloads.cancel.variables === j.id}
              onCancel={(id) => downloads.cancel.mutate(id)}
            />
          ))}
        </ul>
      )}
      <Err error={start.error ?? remove.error ?? packs.error ?? downloads.query.error ?? downloads.cancel.error} />
      <p>
        <small>
          {t('credit')} <a href="https://www.geonames.org">GeoNames</a> (CC BY 4.0)
        </small>
      </p>
    </section>
  );
}

function OfflineMaps({aboveSettled}: {aboveSettled: boolean}) {
  const t = useTranslations('settings.maps');
  const locale = useLocale();
  const id = useId();
  const countryId = `${id}-country`;
  const countryHelpId = `${id}-country-help`;
  const zoomId = `${id}-zoom`;
  const zoomHelpId = `${id}-zoom-help`;
  const regions = useRegions();
  const remove = useApi((id: string) => api(`/tiles/regions/${id}`, 'DELETE'), 'regions');
  const [name, setName] = useState('');
  const [typed, setTyped] = useState(false); // the user wrote the name (a country pick no longer replaces it)
  const [bbox, setBbox] = useState<string[]>(['', '', '', '']);
  const [maxzoom, setMaxzoom] = useState(12);
  const [view, setView] = useState<Bbox | null>(null);
  const [estimates, setEstimates] = useState<Record<string, number>>({});
  const [mapShown, setMapShown] = useState(false);
  const mapSlotRef = useRef<HTMLDivElement>(null);
  const downloads = useDownloadJobs('tile_region', 'regions');
  useEffect(() => {
    if (mapShown) return;
    const show = () => setMapShown(true);
    const onHash = () => {
      if (window.location.hash === '#maps') show();
    };
    window.addEventListener('hashchange', onHash);
    if (window.location.hash === '#maps') {
      const raf = window.requestAnimationFrame(show);
      return () => {
        window.removeEventListener('hashchange', onHash);
        window.cancelAnimationFrame(raf);
      };
    }
    if (window.location.hash === '#online' && !aboveSettled) {
      return () => window.removeEventListener('hashchange', onHash);
    }
    const el = mapSlotRef.current;
    if (!el || typeof IntersectionObserver === 'undefined') {
      if (window.location.hash === '#online') {
        return () => window.removeEventListener('hashchange', onHash);
      }
      const raf = window.requestAnimationFrame(show);
      return () => {
        window.removeEventListener('hashchange', onHash);
        window.cancelAnimationFrame(raf);
      };
    }
    // When opened with #online, ignore the initial observer tick so the link itself never fetches
    // online tiles; mount only if the user later scrolls the map into view or changes hash to #maps.
    let skipFirst = window.location.hash === '#online';
    let io: IntersectionObserver | null = null;
    const raf = window.requestAnimationFrame(() => {
      io = new IntersectionObserver((entries) => {
        if (skipFirst) {
          skipFirst = false;
          return;
        }
        if (entries.some((e) => e.isIntersecting)) {
          show();
          io?.disconnect();
        }
      });
      io.observe(el);
    });
    return () => {
      window.removeEventListener('hashchange', onHash);
      window.cancelAnimationFrame(raf);
      io?.disconnect();
    };
  }, [mapShown, aboveSettled]);
  const nums = bbox.map(Number);
  const valid = name.trim() !== '' && bbox.every((v) => v.trim() !== '' && Number.isFinite(Number(v)));
  const body = {bbox: nums, maxzoom};
  const estimate = useApi((): Promise<{tiles: number; bytes: number}> => api('/tiles/estimate', 'POST', body));
  const start = useApi(
    (estBytes: number | undefined) =>
      api<DownloadJob>('/tiles/regions', 'POST', {...body, name: name.trim()}).then((j) => {
        if (estBytes !== undefined) setEstimates((prev) => ({...prev, [j.id]: estBytes}));
        downloads.track(j);
      }),
    'regions',
  );
  const set = (b: number[]) => {
    setBbox(roundBox(b));
    estimate.reset();
  };
  const countries = countryList(locale);
  const fromCountry = (code: string) => {
    const c = countries.find((x) => x.code === code);
    if (!c) return;
    set(c.bbox);
    setName(nameAfterPick(name, typed, c.name));
  };
  const labels = ['west', 'south', 'east', 'north'] as const;
  return (
    <section id="maps" aria-labelledby="maps-h">
      <h2 id="maps-h">{t('regions')}</h2>
      {regions.data?.items.length === 0 && <p>{t('noRegions')}</p>}
      <ul>
        {regions.data?.items.map((r: Region) => (
          <li key={r.id}>
            {r.name} ({formatMb(r.bytes)}){' '}
            <button type="button" className="btn" disabled={remove.isPending} onClick={() => remove.mutate(r.id)}>
              {t('delete')}
            </button>
          </li>
        ))}
      </ul>
      <Err error={remove.error ?? regions.error} />

      <h3>{t('newRegion')}</h3>
      <p>{t('newHelp')}</p>
      {mapShown ? <MapView onView={setView} /> : <div ref={mapSlotRef} className="map" aria-hidden="true" />}
      <button type="button" className="btn" disabled={!view} onClick={() => view && set(view)}>
        {t('useView')}
      </button>
      <div className="field">
        <div className="label-row">
          <label htmlFor={countryId}>{t('useCountry')}</label>
          <Help id={countryHelpId} text={t('countryHelp')} />
        </div>
        <select
          id={countryId}
          aria-describedby={countryHelpId}
          value={countryOf(countries, bbox)}
          onChange={(e) => fromCountry(e.target.value)}
        >
          <option value="">–</option>
          {countries.map((c) => (
            <option key={c.code} value={c.code}>
              {c.name}
            </option>
          ))}
        </select>
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (valid) start.mutate(estimate.data?.bytes);
        }}
      >
        <label>
          {t('name')}
          <input
            value={name}
            maxLength={100}
            onChange={(e) => {
              setName(e.target.value);
              setTyped(true);
            }}
          />
        </label>
        {labels.map((l, i) => (
          <label key={l}>
            {t(l)}
            <input
              type="number"
              step="any"
              value={bbox[i]}
              onChange={(e) => {
                setBbox(bbox.map((v, j) => (j === i ? e.target.value : v)));
                estimate.reset();
              }}
            />
          </label>
        ))}
        <div className="field">
          <div className="label-row">
            <label htmlFor={zoomId}>{t('maxzoom')}</label>
            <Help id={zoomHelpId} text={t('zoomHelp')} />
          </div>
          <select
            id={zoomId}
            aria-describedby={zoomHelpId}
            value={maxzoom}
            onChange={(e) => (setMaxzoom(Number(e.target.value)), estimate.reset())}
          >
            {[6, 8, 10, 11, 12, 13, 14, 15].map((z) => (
              <option key={z} value={z}>
                {z}
              </option>
            ))}
          </select>
        </div>
        <button type="button" className="btn" disabled={!valid || estimate.isPending} onClick={() => estimate.mutate(undefined)}>
          {t('estimate')}
        </button>
        {estimate.data && (
          <p role="status">{t('estimateResult', {tiles: estimate.data.tiles, size: formatMb(estimate.data.bytes)})}</p>
        )}
        <button type="submit" className="btn" disabled={!valid || start.isPending}>
          {t('download')}
        </button>
        <Err error={estimate.error ?? start.error} />
      </form>
      {downloads.rows.length > 0 && (
        <ul className="downloads" aria-label={t('regionDownloads')}>
          {downloads.rows.map((j) => {
            const z = regionZoom(j);
            return (
              <DownloadRow
                key={j.id}
                job={j}
                label={regionName(j)}
                detail={z !== null ? t('zoomShort', {z}) : undefined}
                totalBytes={jobTotalBytes(j, estimates)}
                cancelling={downloads.cancel.isPending && downloads.cancel.variables === j.id}
                onCancel={(id) => downloads.cancel.mutate(id)}
              />
            );
          })}
        </ul>
      )}
      <Err error={downloads.query.error ?? downloads.cancel.error} />
      <p>
        <small>{t('credit')}</small>
      </p>
    </section>
  );
}

function OnlineTiles() {
  const t = useTranslations('settings.maps');
  const id = useId();
  const onlineHelpId = `${id}-online-help`;
  const sourceId = `${id}-source`;
  const sourceHelpId = `${id}-source-help`;
  const cfg = useTileConfig();
  const [url, setUrl] = useState<string | null>(null); // null = untouched
  const save = useApi(
    (c: {online: boolean; source_url: string | null}) => api('/tiles/config', 'PUT', c).then(() => setUrl(null)),
    'tileconfig',
  );
  if (!cfg.data) return <Err error={cfg.error} />;
  return (
    <>
      <h3>{t('online')}</h3>
      <div className="field">
        <div className="label-row">
          <label className="check">
            <input
              type="checkbox"
              checked={cfg.data.online}
              aria-describedby={onlineHelpId}
              onChange={(e) => save.mutate({...cfg.data, online: e.target.checked})}
            />
            {t('onlineTiles')}
          </label>
          <Help id={onlineHelpId} text={t('onlineHelp')} />
        </div>
      </div>
      <div className="field">
        <div className="label-row">
          <label htmlFor={sourceId}>{t('sourceUrl')}</label>
          <Help id={sourceHelpId} text={t('sourceHelp')} />
        </div>
        <input
          id={sourceId}
          type="url"
          aria-describedby={sourceHelpId}
          value={url ?? cfg.data.source_url ?? ''}
          onChange={(e) => setUrl(e.target.value)}
        />
      </div>
      <button
        type="button"
        className="btn"
        disabled={url === null || save.isPending}
        onClick={() => save.mutate({...cfg.data, source_url: url?.trim() || null})}
      >
        {t('save')}
      </button>
      <Err error={save.error ?? cfg.error} />
    </>
  );
}

function Nominatim() {
  const t = useTranslations('settings.places');
  const id = useId();
  const nomHelpId = `${id}-nom-help`;
  const cfg = useGeoConfig();
  const [url, setUrl] = useState<string | null>(null); // null = untouched
  const save = useApi(
    (c: {nominatim_url: string | null; nominatim_enabled: boolean}) => api('/geo/config', 'PUT', c).then(() => setUrl(null)),
    'geoconfig',
  );
  if (!cfg.data) return <Err error={cfg.error} />;
  const enabled = cfg.data.nominatim_enabled;
  return (
    <>
      <h3>{t('nominatim')}</h3>
      <div className="field">
        <div className="label-row">
          <label className="check">
            <input
              type="checkbox"
              checked={enabled}
              disabled={save.isPending}
              aria-describedby={nomHelpId}
              onChange={(e) => save.mutate({nominatim_url: cfg.data.nominatim_url, nominatim_enabled: e.target.checked})}
            />
            {t('nominatimOn')}
          </label>
          <Help id={nomHelpId} text={t('nominatimHelp')} />
        </div>
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (url !== null) save.mutate({nominatim_url: url.trim() || null, nominatim_enabled: enabled});
        }}
      >
        <label>
          {t('nominatimUrl')}
          <input type="url" value={url ?? cfg.data.nominatim_url} onChange={(e) => setUrl(e.target.value)} />
        </label>
        <button type="submit" className="btn" disabled={url === null || save.isPending}>
          {t('save')}
        </button>
        <Err error={save.error ?? cfg.error} />
      </form>
    </>
  );
}

function OnlineSection() {
  const t = useTranslations('settings.places');
  return (
    <section id="online" aria-labelledby="online-h">
      <h2 id="online-h">{t('online')}</h2>
      <OnlineTiles />
      <Nominatim />
    </section>
  );
}

function FavouriteRow({fav}: {fav: Favourite}) {
  const t = useTranslations('settings.places');
  const [name, setName] = useState<string | null>(null);
  const rename = useApi((n: string) => api(`/places/${fav.id}`, 'PATCH', {name: n}).then(() => setName(null)), 'places');
  const remove = useApi(() => api(`/places/${fav.id}`, 'DELETE'), 'places');
  return (
    <li>
      <input aria-label={t('favouriteName')} value={name ?? fav.name} onChange={(e) => setName(e.target.value)} />{' '}
      <small>
        {fav.lat.toFixed(4)}, {fav.lon.toFixed(4)}
      </small>{' '}
      <button type="button" className="btn" disabled={!name?.trim() || rename.isPending} onClick={() => rename.mutate(name!.trim())}>
        {t('save')}
      </button>
      <button type="button" className="btn" disabled={remove.isPending} onClick={() => remove.mutate(undefined)}>
        {t('delete')}
      </button>
      <Err error={rename.error ?? remove.error} />
    </li>
  );
}

function Favourites() {
  const t = useTranslations('settings.places');
  const favs = useFavourites();
  return (
    <section aria-labelledby="fav-h">
      <h2 id="fav-h">{t('favourites')}</h2>
      {favs.data?.items.length === 0 && <p>{t('noFavourites')}</p>}
      <ul>{favs.data?.items.map((f) => <FavouriteRow key={f.id} fav={f} />)}</ul>
      <Err error={favs.error} />
    </section>
  );
}

export default function Page() {
  const t = useTranslations('settings.places');
  const packs = useQuery({queryKey: ['packs'], queryFn: () => api<Packs>('/geo/packs')});
  const packDownloads = useDownloadJobs('geo_pack', 'packs');
  const aboveSettled = !packs.isPending && !packDownloads.query.isPending;
  useEffect(() => {
    const scrollToHash = () => {
      const target = window.location.hash.slice(1);
      if (target === 'maps' || target === 'online') {
        document.getElementById(target)?.scrollIntoView();
      }
    };
    scrollToHash();
    window.addEventListener('hashchange', scrollToHash);
    return () => window.removeEventListener('hashchange', scrollToHash);
  }, [aboveSettled]);
  return (
    <>
      <SettingsNav />
      <h1>{t('title')}</h1>
      <GeoPacks packs={packs} downloads={packDownloads} />
      <OfflineMaps aboveSettled={aboveSettled} />
      <OnlineSection />
      <Favourites />
    </>
  );
}
