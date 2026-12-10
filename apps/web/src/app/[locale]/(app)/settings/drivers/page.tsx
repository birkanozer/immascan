'use client';
import {useQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useState} from 'react';
import {SettingsNav} from '@/components/settings-nav';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {useApi} from '@/lib/geo';
import type {Drivers, DriverUpload} from '@/lib/scan';

function Err({error}: {error: unknown}) {
  const t = useTranslations();
  return error ? <p role="alert">{t(errorKey(errorCode(error)))}</p> : null;
}

export default function Page() {
  const t = useTranslations('settings.drivers');
  const tr = useTranslations();
  const drivers = useQuery({queryKey: ['drivers'], queryFn: () => api<Drivers>('/drivers')});
  const [over, setOver] = useState(false);
  const [results, setResults] = useState<DriverUpload['items']>([]);
  const upload = useApi((files: File[]) => {
    const body = new FormData();
    files.forEach((f) => body.append('files', f));
    return api<DriverUpload>('/drivers/files', 'POST', body).then((r) => setResults(r.items));
  }, 'drivers');
  const remove = useApi((sha: string) => api(`/drivers/files/${sha}`, 'DELETE'), 'drivers');
  const licence = useApi((accepted: boolean) => api('/drivers/licence', 'PUT', {accepted}), 'drivers');
  const retry = useApi(() => api('/drivers/retry', 'POST'), 'drivers');
  const [ip, setIp] = useState('');
  const network = useApi(
    (ips: string[]) => api('/drivers/network', 'PUT', {ips}).then(() => setIp('')),
    'drivers',
    'scanners',
  );
  const d = drivers.data;
  const take = (list: FileList | null) => list?.length && upload.mutate(Array.from(list));

  return (
    <>
      <SettingsNav />
      <h1>{t('title')}</h1>
      <p>{t('intro')}</p>
      <Err error={drivers.error} />
      {d && (
        <>
          <section aria-labelledby="dl-h">
            <h2 id="dl-h">{t('download')}</h2>
            <p>{t('downloadHelp')}</p>
            <ul>
              {d.allowlist.map((e) => (
                <li key={e.sha256}>
                  {t(`for.${e.arch === 'amd64' ? 'amd64' : 'arm64'}`)}: <code>{e.name}</code> (
                  <a href={e.page} target="_blank" rel="noreferrer noopener">
                    {t('epsonPage')}
                  </a>
                  )
                </li>
              ))}
            </ul>
          </section>

          <section aria-labelledby="up-h">
            <h2 id="up-h">{t('files')}</h2>
            <div
              className={over ? 'dropzone over' : 'dropzone'}
              onDragOver={(e) => {
                e.preventDefault();
                setOver(true);
              }}
              onDragLeave={() => setOver(false)}
              onDrop={(e) => {
                e.preventDefault();
                setOver(false);
                take(e.dataTransfer.files);
              }}
            >
              <p>{t('drop')}</p>
              <label>
                {t('choose')}
                <input
                  type="file"
                  multiple
                  accept=".gz,.deb"
                  disabled={upload.isPending}
                  onChange={(e) => {
                    take(e.target.files);
                    e.target.value = '';
                  }}
                />
              </label>
              {upload.isPending && <p aria-busy="true">{t('uploading')}</p>}
            </div>
            <Err error={upload.error} />
            {results.length > 0 && (
              <ul aria-live="polite">
                {results.map((r, i) => (
                  <li key={i} role={r.result === 'unknown' || r.error ? 'alert' : undefined}>
                    {r.name}: {r.error ? tr(errorKey(r.error)) : t(`result.${r.result}`)}
                  </li>
                ))}
              </ul>
            )}
            {d.files.length ? (
              <ul>
                {d.files.map((f) => (
                  <li key={f.sha256}>
                    <code>{f.name}</code> ({f.version}, {f.arch}){' '}
                    <button type="button" className="btn danger" onClick={() => remove.mutate(f.sha256)}>
                      {t('remove')}
                    </button>
                  </li>
                ))}
              </ul>
            ) : (
              <p>{t('noFiles')}</p>
            )}
            <Err error={remove.error} />
          </section>

          <section aria-labelledby="lic-h">
            <h2 id="lic-h">{t('licence')}</h2>
            <p>{t('licenceText')}</p>
            <label>
              <input
                type="checkbox"
                checked={d.licence_accepted}
                disabled={licence.isPending}
                onChange={(e) => licence.mutate(e.target.checked)}
              />{' '}
              {t('accept')}
            </label>
            <Err error={licence.error} />
          </section>

          <section aria-labelledby="net-h">
            <h2 id="net-h">{t('network')}</h2>
            <p>{t('networkHelp')}</p>
            {d.network.length > 0 && (
              <ul>
                {d.network.map((n) => (
                  <li key={n}>
                    <code>{n}</code>{' '}
                    <button
                      type="button"
                      className="btn danger"
                      onClick={() => network.mutate(d.network.filter((x) => x !== n))}
                    >
                      {t('remove')}
                    </button>
                  </li>
                ))}
              </ul>
            )}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                if (ip.trim()) network.mutate([...d.network, ip.trim()]);
              }}
            >
              <label>
                {t('ip')}
                <input value={ip} onChange={(e) => setIp(e.target.value)} inputMode="decimal" />
              </label>{' '}
              <button type="submit" className="btn" disabled={network.isPending}>
                {t('add')}
              </button>
            </form>
            <Err error={network.error} />
          </section>

          <section aria-labelledby="st-h">
            <h2 id="st-h">{t('status')}</h2>
            <p>
              {t(`state.${d.status.state}`, {version: d.status.version ?? '', arch: d.status.arch ?? ''})}
              {d.status.state === 'prepared' && ` ${t(d.status.plugin ? 'withPlugin' : 'withoutPlugin')}`}
            </p>
            {d.status.log_tail.length > 0 && <pre>{d.status.log_tail.join('\n')}</pre>}
            {d.status.state === 'failed' && !d.status.restart_needed && (
              <button type="button" className="btn" disabled={retry.isPending} onClick={() => retry.mutate(undefined)}>
                {t('retry')}
              </button>
            )}
            <Err error={retry.error} />
            {d.status.restart_needed && (
              <p role="status">
                {t('restart')} <code>docker compose up -d</code>
              </p>
            )}
          </section>
        </>
      )}
    </>
  );
}
