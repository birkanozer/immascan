'use client';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useLocale, useTranslations} from 'next-intl';
import {useEffect, useState} from 'react';
import {MapView} from '@/components/map-view';
import {SettingsNav} from '@/components/settings-nav';
import {api} from '@/lib/api';
import {countryList, countryOf, nameAfterPick, roundBox} from '@/lib/countries';
import {errorCode, errorKey} from '@/lib/errors';
import {type Job, useApi, useJob} from '@/lib/geo';
import type {Bbox, Region} from '@/lib/map-style';
import {useRegions, useTileConfig} from '@/lib/maps';

const mb = (n: number) => `${(n / 1e6).toFixed(n < 1e7 ? 1 : 0)} MB`;

function Err({error}: {error: unknown}) {
  const t = useTranslations();
  return error ? <p role="alert">{t(errorKey(errorCode(error)))}</p> : null;
}

function Online() {
  const t = useTranslations('settings.maps');
  const cfg = useTileConfig();
  const [url, setUrl] = useState<string | null>(null); // null = untouched
  const save = useApi(
    (c: {online: boolean; source_url: string | null}) => api('/tiles/config', 'PUT', c).then(() => setUrl(null)),
    'tileconfig',
  );
  if (!cfg.data) return null;
  return (
    <section aria-labelledby="online-h">
      <h2 id="online-h">{t('online')}</h2>
      <label>
        <input
          type="checkbox"
          checked={cfg.data.online}
          onChange={(e) => save.mutate({...cfg.data, online: e.target.checked})}
        />{' '}
        {t('onlineTiles')}
      </label>
      <p>{t('onlineHelp')}</p>
      <label>
        {t('sourceUrl')}
        <input type="url" value={url ?? cfg.data.source_url ?? ''} onChange={(e) => setUrl(e.target.value)} />
      </label>
      <button
        type="button"
        className="btn"
        disabled={url === null || save.isPending}
        onClick={() => save.mutate({...cfg.data, source_url: url?.trim() || null})}
      >
        {t('save')}
      </button>
      <p>
        <small>{t('sourceHelp')}</small>
      </p>
      <Err error={save.error ?? cfg.error} />
    </section>
  );
}

function Regions() {
  const t = useTranslations('settings.maps');
  const regions = useRegions();
  const remove = useApi((id: string) => api(`/tiles/regions/${id}`, 'DELETE'), 'regions');
  return (
    <section aria-labelledby="regions-h">
      <h2 id="regions-h">{t('regions')}</h2>
      {regions.data?.items.length === 0 && <p>{t('noRegions')}</p>}
      <ul>
        {regions.data?.items.map((r: Region) => (
          <li key={r.id}>
            {r.name} ({mb(r.bytes)}){' '}
            <button type="button" className="btn" disabled={remove.isPending} onClick={() => remove.mutate(r.id)}>
              {t('delete')}
            </button>
          </li>
        ))}
      </ul>
      <Err error={remove.error ?? regions.error} />
    </section>
  );
}

function NewRegion() {
  const t = useTranslations('settings.maps');
  const locale = useLocale();
  const [name, setName] = useState('');
  const [typed, setTyped] = useState(false); // the user wrote the name (a country pick no longer replaces it)
  const [bbox, setBbox] = useState<string[]>(['', '', '', '']);
  const [maxzoom, setMaxzoom] = useState(12);
  const [view, setView] = useState<Bbox | null>(null);
  const [jobId, setJobId] = useState<string | null>(null);
  const job = useJob(jobId);
  const running = job.data !== undefined && ['queued', 'running'].includes(job.data.status);
  const nums = bbox.map(Number);
  const valid = name.trim() !== '' && bbox.every((v) => v.trim() !== '' && Number.isFinite(Number(v)));
  const body = {bbox: nums, maxzoom};
  const estimate = useApi((): Promise<{tiles: number; bytes: number}> => api('/tiles/estimate', 'POST', body));
  const start = useApi(
    () => api<Job>('/tiles/regions', 'POST', {...body, name: name.trim()}).then((j) => setJobId(j.id)),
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
  const qc = useQueryClient();
  const jobStatus = job.data?.status;
  useEffect(() => {
    if (jobStatus === 'done') void qc.invalidateQueries({queryKey: ['regions']});
  }, [jobStatus, qc]);
  const labels = ['west', 'south', 'east', 'north'] as const;
  return (
    <section aria-labelledby="new-h">
      <h2 id="new-h">{t('newRegion')}</h2>
      <p>{t('newHelp')}</p>
      <MapView onView={setView} />
      <button type="button" className="btn" disabled={!view} onClick={() => view && set(view)}>
        {t('useView')}
      </button>
      <label>
        {t('useCountry')}
        <select value={countryOf(countries, bbox)} onChange={(e) => fromCountry(e.target.value)}>
          <option value="">–</option>
          {countries.map((c) => (
            <option key={c.code} value={c.code}>
              {c.name}
            </option>
          ))}
        </select>
      </label>
      <p>
        <small>{t('countryHelp')}</small>
      </p>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (valid) start.mutate(undefined);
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
        <label>
          {t('maxzoom')}
          <select value={maxzoom} onChange={(e) => (setMaxzoom(Number(e.target.value)), estimate.reset())}>
            {[6, 8, 10, 11, 12, 13, 14, 15].map((z) => (
              <option key={z} value={z}>
                {z}
              </option>
            ))}
          </select>
        </label>
        <p>
          <small>{t('zoomHelp')}</small>
        </p>
        <button type="button" className="btn" disabled={!valid || estimate.isPending} onClick={() => estimate.mutate(undefined)}>
          {t('estimate')}
        </button>
        {estimate.data && (
          <p role="status">{t('estimateResult', {tiles: estimate.data.tiles, size: mb(estimate.data.bytes)})}</p>
        )}
        <button type="submit" className="btn" disabled={!valid || start.isPending || running}>
          {running ? t('downloading') : t('download')}
        </button>
        {job.data?.status === 'failed' && <p role="alert">{t('failed')}</p>}
        <Err error={estimate.error ?? start.error} />
      </form>
    </section>
  );
}

export default function Page() {
  const t = useTranslations('settings.maps');
  return (
    <>
      <SettingsNav />
      <h1>{t('title')}</h1>
      <Online />
      <Regions />
      <NewRegion />
      <p>
        <small>{t('credit')}</small>
      </p>
    </>
  );
}
