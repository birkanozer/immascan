'use client';
import {useQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useState} from 'react';
import {SettingsNav} from '@/components/settings-nav';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {useApi} from '@/lib/geo';
import {commonFile, fileFor, hasSupporting, newestDownloads, unsupportedBy, type Drivers, type DriverUpload} from '@/lib/scan';

function Err({error}: {error: unknown}) {
  const t = useTranslations();
  return error ? <p role="alert">{t(errorKey(errorCode(error)))}</p> : null;
}

/** R1: a release that lacks a connected scanner is kept (it may suit others), with this note. */
function Lacks({version, d}: {version: string | null; d: Drivers}) {
  const t = useTranslations('settings.drivers');
  const names = version ? unsupportedBy(version, d.scanners) : [];
  if (!version || !names.length) return null;
  const file = commonFile(d.allowlist, d.arch, d.scanners.filter((s) => names.includes(s.name)));
  return (
    <p role="status">
      {t(file ? 'lacks' : 'lacksNoFile', {version, models: names.join(', '), file: file?.name ?? ''})}
    </p>
  );
}

export default function Page() {
  const t = useTranslations('settings.drivers');
  const tr = useTranslations();
  const drivers = useQuery({
    queryKey: ['drivers'],
    queryFn: () => api<Drivers>('/drivers'),
    // the drivers watcher prepares within seconds (a source build takes longer): follow it
    refetchInterval: (q) => (q.state.data?.status.pending ? 2000 : false),
  });
  const [over, setOver] = useState(false);
  const [results, setResults] = useState<DriverUpload['items']>([]);
  const [folders, setFolders] = useState<string[]>([]);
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
  const take = (files: File[], dropped: string[] = []) => {
    setFolders(dropped);
    setResults([]);
    upload.reset();
    if (files.length) upload.mutate(files);
  };
  const downloads = d ? newestDownloads(d.allowlist) : [];
  const mine = downloads.find((e) => e.arch === d?.arch) ?? downloads[0];
  const site = d?.brands.find((b) => b.id === 'epson')?.site; // each brand links its own site

  return (
    <>
      <SettingsNav />
      <h1>{t('title')}</h1>
      <p>{t('intro')}</p>
      <Err error={drivers.error} />
      {d && (
        <>
          <section aria-labelledby="br-h">
            <h2 id="br-h">{t('brands')}</h2>
            <p>{t('brandsHelp')}</p>
            <ul>
              {d.brands.map((b) => (
                <li key={b.id}>
                  {b.name} ({b.driver}): {t(`brand.${b.status}`)} (
                  <a href={b.site} target="_blank" rel="noreferrer noopener">
                    {t('brandSite', {name: b.name})}
                  </a>
                  )
                </li>
              ))}
            </ul>
          </section>

          <section aria-labelledby="dl-h">
            <h2 id="dl-h">{t('download')}</h2>
            <p>{t('downloadHelp', {newest: mine?.version ?? ''})}</p>
            <ul>
              {downloads.map((e) => (
                <li key={e.sha256}>
                  {t(`for.${e.arch === 'amd64' ? 'amd64' : 'arm64'}`)}
                  {e.arch === d.arch && ` (${t('thisSystem')})`}: <code>{e.name}</code> (
                  <a href={site} target="_blank" rel="noreferrer noopener">
                    {t('epsonPage')}
                  </a>
                  )
                </li>
              ))}
            </ul>
            <p>{t('windows')}</p>
            <h3>{t('yourScanners')}</h3>
            {d.scanners.length ? (
              <ul>
                {d.scanners.map((sc) => {
                  const file = sc.releases && fileFor(d.allowlist, d.arch, sc.releases);
                  const name = sc.usb && sc.usb !== sc.name ? `${sc.name} (USB ${sc.usb})` : sc.name;
                  return (
                    <li key={sc.name}>
                      {sc.releases === null
                        ? t('scanner.unknown', {name})
                        : !sc.releases.length
                          ? t('scanner.none', {name})
                          : hasSupporting(d.files, d.arch, sc.releases)
                            ? t('scanner.added', {name, versions: sc.releases.join(', ')})
                            : t(file ? 'scanner.supported' : 'scanner.supportedNoFile', {
                              name,
                              versions: sc.releases.join(', '),
                              file: file?.name ?? '',
                            })}
                    </li>
                  );
                })}
              </ul>
            ) : (
              <p>{t('noScanners')}</p>
            )}
            <h3>{t('known')}</h3>
            <ul>
              {d.releases.map((r) => (
                <li key={r.version}>
                  {t('release', {version: r.version, devices: r.devices})}
                  {r.models.length > 0 && ` ${t('releaseModels', {models: r.models.join(', ')})}`}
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
                // a dropped folder arrives as a file that cannot be read: name it instead
                const files: File[] = [];
                const dropped: string[] = [];
                for (const item of Array.from(e.dataTransfer.items)) {
                  const entry = item.kind === 'file' ? item.webkitGetAsEntry() : null;
                  const file = item.kind === 'file' ? item.getAsFile() : null;
                  if (entry?.isDirectory) dropped.push(entry.name);
                  else if (file) files.push(file);
                }
                take(files, dropped);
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
                    take(Array.from(e.target.files ?? []));
                    e.target.value = '';
                  }}
                />
              </label>
              {upload.isPending && <p aria-busy="true">{t('uploading')}</p>}
            </div>
            <Err error={upload.error} />
            {results.length + folders.length > 0 && (
              <ul aria-live="polite">
                {folders.map((name) => (
                  <li key={`folder-${name}`} role="alert">
                    {name}: {t('reason.driver_folder')}
                  </li>
                ))}
                {results.map((r, i) => (
                  <li key={i} role={r.result === 'rejected' || r.error ? 'alert' : undefined}>
                    {r.name}:{' '}
                    {r.error
                      ? tr(errorKey(r.error))
                      : r.result === 'rejected'
                        ? t(`reason.${r.reason}`, {
                            newest: mine?.version ?? '',
                            file: mine?.name ?? '',
                            arch: d.arch,
                            other: r.file?.arch ?? '',
                          })
                        : t(`result.${r.result}`)}
                    {r.file && r.result !== 'rejected' && <Lacks version={r.file.version} d={d} />}
                    {r.result === 'rejected' && mine && (
                      <>
                        {' '}
                        <a href={site} target="_blank" rel="noreferrer noopener">
                          {t('epsonPage')}
                        </a>
                      </>
                    )}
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
                    <Lacks version={f.version} d={d} />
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
            {d.status.state === 'prepared' && <Lacks version={d.status.version} d={d} />}
            {d.status.state === 'prepared' && d.status.unused.length > 0 && (
              <p role="status">{t('unused', {files: d.status.unused.join(', '), version: d.status.version ?? ''})}</p>
            )}
            {d.status.log_tail.length > 0 && <pre>{d.status.log_tail.join('\n')}</pre>}
            {d.status.state === 'failed' && d.status.kept && <p>{t('kept', {version: d.status.kept})}</p>}
            {d.status.state === 'failed' && !d.status.pending && (
              <button type="button" className="btn" disabled={retry.isPending} onClick={() => retry.mutate(undefined)}>
                {t('retry')}
              </button>
            )}
            <Err error={retry.error} />
            {d.status.pending &&
              (d.status.stalled ? (
                <p role="status">
                  {t('stalled')} <code>docker compose up -d</code>
                </p>
              ) : (
                <p role="status" aria-busy="true">
                  {t('preparing')}
                </p>
              ))}
          </section>
        </>
      )}
    </>
  );
}
