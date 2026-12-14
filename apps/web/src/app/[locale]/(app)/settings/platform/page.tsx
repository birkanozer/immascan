'use client';
import {useQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {SettingsNav} from '@/components/settings-nav';
import {Link} from '@/i18n/navigation';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import type {Platform} from '@/lib/scan';

export default function Page() {
  const t = useTranslations();
  const platform = useQuery({queryKey: ['platform'], queryFn: () => api<Platform>('/platform')});
  const p = platform.data;
  const yesNo = (v: boolean) => t(v ? 'platform.yes' : 'platform.no');

  return (
    <>
      <SettingsNav />
      <h1>{t('platform.title')}</h1>
      {platform.isError && <p role="alert">{t(errorKey(errorCode(platform.error)))}</p>}
      {platform.isPending && <p aria-busy="true">{t('app.loading')}</p>}
      {p && (
        <>
          <h2>{t('platform.thisInstall')}</h2>
          <dl>
            <dt>{t('platform.arch')}</dt>
            <dd>{p.arch}</dd>
            <dt>{t('platform.version')}</dt>
            <dd>{p.version}</dd>
            <dt>{t('platform.saneBackends')}</dt>
            <dd>{p.sane_backends.length ? p.sane_backends.join(', ') : t('platform.none')}</dd>
            <dt>{t('platform.usb')}</dt>
            <dd>{yesNo(p.usb_bus)}</dd>
            <dt>{t('platform.mdns')}</dt>
            <dd>{yesNo(p.mdns)}</dd>
            <dt>{t('platform.scanners')}</dt>
            <dd>{t('platform.scannersValue', p.scanners)}</dd>
            <dt>{t('platform.epsonscan2')}</dt>
            <dd>
              {t(`settings.drivers.state.${p.epsonscan2.state}`, {
                version: p.epsonscan2.version ?? '',
                arch: p.epsonscan2.arch ?? '',
              })}{' '}
              <Link href="/settings/drivers">{t('settings.drivers.title')}</Link>
              {p.epsonscan2.log_tail.length > 0 && <pre>{p.epsonscan2.log_tail.join('\n')}</pre>}
            </dd>
            <dt>{t('platform.worker')}</dt>
            <dd>
              {t(`platform.workerState.${p.worker ?? 'app'}`)}
              {p.worker === null && <p>{t('platform.workerHint')}</p>}
            </dd>
          </dl>
          <h2>{t('platform.matrix')}</h2>
          <div className="scroll" role="region" tabIndex={0} aria-label={t('platform.matrix')}>
            <table>
              <thead>
                <tr>
                  <th scope="col">{t('platform.feature')}</th>
                  {p.matrix.platforms.map((id) => (
                    <th key={id} scope="col">
                      {t(`platform.platforms.${id}`)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {p.matrix.features.map((f) => (
                  <tr key={f.id}>
                    <th scope="row">{t(`platform.features.${f.id}`)}</th>
                    {p.matrix.platforms.map((id) => (
                      <td key={id}>{t(`platform.values.${f.support[id]}`)}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <ul>
            {p.matrix.notes.map((n) => (
              <li key={n}>{t(`platform.notes.${n}`)}</li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}
