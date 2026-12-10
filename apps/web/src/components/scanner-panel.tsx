'use client';
import {useMutation, useQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useState} from 'react';
import {AddScanner} from '@/components/add-scanner';
import {JobLine} from '@/components/job-line';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {type ColourChoice, colourValue, type Job, lossyOnly, lowDpi, type Options, pickDpi, type Scanner} from '@/lib/scan';

export function ScannerPanel({colour}: {colour: ColourChoice}) {
  const t = useTranslations();
  const scanners = useQuery({queryKey: ['scanners'], queryFn: () => api<Scanner[]>('/scanners')});
  const [picked, setPicked] = useState('');
  const [dpiChoice, setDpi] = useState<number>();
  const [modeChoice, setMode] = useState('');
  const [jobs, setJobs] = useState<string[]>([]);
  const id = scanners.data?.some((s) => s.id === picked) ? picked : (scanners.data?.[0]?.id ?? '');
  const options = useQuery({
    queryKey: ['options', id],
    queryFn: () => api<Options>(`/scanners/${id}/options`),
    enabled: !!id,
  });
  const opts = options.data;
  // a stale choice (other scanner) falls back to the default
  const dpi = opts && dpiChoice && opts.resolutions.includes(dpiChoice) ? dpiChoice : opts && pickDpi(opts.resolutions);
  const mode = opts && opts.modes.includes(modeChoice) ? modeChoice : opts?.modes.includes('color') ? 'color' : opts?.modes[0];
  const scan = useMutation({
    mutationFn: () => api<Job>('/scans', 'POST', {scanner_id: id, dpi, mode, auto_colour: colourValue(colour)}),
    onSuccess: (job) => setJobs((j) => [job.id, ...j]),
  });
  const error = scanners.error ?? options.error ?? scan.error;

  return (
    <section aria-labelledby="scan-title">
      <h2 id="scan-title">{t('scan.scanner')}</h2>
      <div className="row">
        {scanners.isPending ? (
          <span aria-busy="true">{t('app.loading')}</span>
        ) : scanners.data?.length ? (
          <label>
            {t('scan.scanner')}
            <select value={id} onChange={(e) => setPicked(e.target.value)}>
              {scanners.data.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
        ) : (
          <p>{t('scan.noScanners')}</p>
        )}
        <AddScanner onAdded={setPicked} />
      </div>
      {opts && (
        <div className="row">
          <label>
            {t('scan.resolution')}
            <select value={dpi} onChange={(e) => setDpi(Number(e.target.value))}>
              {opts.resolutions.map((d) => (
                <option key={d} value={d}>
                  {t('scan.dpi', {dpi: d})}
                </option>
              ))}
            </select>
          </label>
          <label>
            {t('scan.mode')}
            <select value={mode} onChange={(e) => setMode(e.target.value)}>
              {opts.modes.map((m) => (
                <option key={m} value={m}>
                  {t(`scan.modes.${m}`)}
                </option>
              ))}
            </select>
          </label>
          <button type="button" className="btn primary" disabled={scan.isPending} onClick={() => scan.mutate()}>
            {t('scan.start')}
          </button>
        </div>
      )}
      {opts && lossyOnly(opts.formats) && <p>{t('scan.lossy')}</p>}
      {opts && lowDpi(opts.resolutions) && <p>{t('scan.lowDpi')}</p>}
      {error && <p role="alert">{t(errorKey(errorCode(error)))}</p>}
      <ul className="jobs">
        {jobs.map((j) => (
          <JobLine key={j} id={j} label={t('scan.job')} />
        ))}
      </ul>
    </section>
  );
}
