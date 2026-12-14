'use client';
import {useLocale, useTranslations} from 'next-intl';
import {useEffect, useState} from 'react';
import {SettingsNav} from '@/components/settings-nav';
import {api} from '@/lib/api';
import {byLabel} from '@/lib/countries';
import {errorCode, errorKey} from '@/lib/errors';
import {type Favourite, type Job, useApi, useFavourites, useGeoConfig, useJob} from '@/lib/geo';
import {useQuery} from '@tanstack/react-query';

type Packs = {available: string[]; installed: {id: string; rows: number; downloaded_at: string}[]};

function Err({error}: {error: unknown}) {
  const t = useTranslations();
  return error ? <p role="alert">{t(errorKey(errorCode(error)))}</p> : null;
}

function GeoPacks() {
  const t = useTranslations('settings.places');
  const locale = useLocale();
  const packs = useQuery({queryKey: ['packs'], queryFn: () => api<Packs>('/geo/packs')});
  const [pack, setPack] = useState('cities15000');
  const [jobId, setJobId] = useState<string | null>(null);
  const job = useJob(jobId);
  const running = job.data !== undefined && ['queued', 'running'].includes(job.data.status);
  const start = useApi((p: string) => api<Job>(`/geo/packs/${p}`, 'POST').then((j) => setJobId(j.id)), 'packs');
  const remove = useApi((p: string) => api(`/geo/packs/${p}`, 'DELETE'), 'packs');
  const jobStatus = job.data?.status;
  const refetchPacks = packs.refetch;
  useEffect(() => {
    if (jobStatus === 'done' || jobStatus === 'failed') void refetchPacks();
  }, [jobStatus, refetchPacks]);
  const label = (id: string) =>
    id.startsWith('cities') ? t('cities', {n: id.slice(6)}) : (new Intl.DisplayNames(locale, {type: 'region'}).of(id) ?? id);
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
          {packs.data && byLabel(packs.data.available, label, locale).map((id) => (
            <option key={id} value={id}>
              {label(id)}
            </option>
          ))}
        </select>
      </label>
      <button type="button" className="btn" disabled={start.isPending || running} onClick={() => start.mutate(pack)}>
        {running ? t('downloading') : t('download')}
      </button>
      {job.data?.status === 'failed' && <p role="alert">{t('packFailed')}</p>}
      <Err error={start.error ?? remove.error ?? packs.error} />
      <p>
        <small>
          {t('credit')} <a href="https://www.geonames.org">GeoNames</a> (CC BY 4.0)
        </small>
      </p>
    </section>
  );
}

function Nominatim() {
  const t = useTranslations('settings.places');
  const cfg = useGeoConfig();
  const [url, setUrl] = useState<string | null>(null); // null = untouched
  const save = useApi(
    (c: {nominatim_url: string | null; nominatim_enabled: boolean}) => api('/geo/config', 'PUT', c).then(() => setUrl(null)),
    'geoconfig',
  );
  if (!cfg.data) return <Err error={cfg.error} />;
  const enabled = cfg.data.nominatim_enabled;
  return (
    <section aria-labelledby="nom-h">
      <h2 id="nom-h">{t('nominatim')}</h2>
      <label className="check">
        <input
          type="checkbox"
          checked={enabled}
          disabled={save.isPending}
          onChange={(e) => save.mutate({nominatim_url: cfg.data.nominatim_url, nominatim_enabled: e.target.checked})}
        />
        {t('nominatimOn')}
      </label>
      <p>
        <small>{t('nominatimHelp')}</small>
      </p>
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
  return (
    <>
      <SettingsNav />
      <h1>{t('title')}</h1>
      <Favourites />
      <GeoPacks />
      <Nominatim />
    </>
  );
}
