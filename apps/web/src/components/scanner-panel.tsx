'use client';
import {useMutation, useQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useState} from 'react';
import {ColourSelect} from '@/components/colour-select';
import {JobLine} from '@/components/job-line';
import {Link} from '@/i18n/navigation';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {
  type ColourChoice,
  colourChoice,
  colourValue,
  type Job,
  LAST_SCANNER,
  lossyOnly,
  lowDpi,
  type Options,
  type Scanner,
  startDpi,
  startMode,
  startScanner,
} from '@/lib/scan';

/** Scan with one of the scanners added in Settings. Dpi, mode and colour start from its presets
 * and can be changed for this scan. `onScanned` gets a scan job this panel saw finish. */
export function ScannerPanel({onScanned}: {onScanned?: (job: Job) => void}) {
  const t = useTranslations();
  const scanners = useQuery({queryKey: ['scanners'], queryFn: () => api<Scanner[]>('/scanners')});
  const [picked, setPicked] = useState('');
  const [dpiChoice, setDpi] = useState<number>();
  const [modeChoice, setMode] = useState('');
  const [colourPick, setColour] = useState<ColourChoice | null>(null);
  const [jobs, setJobs] = useState<string[]>([]);
  const list = scanners.data ?? [];
  const last = typeof window === 'undefined' ? null : localStorage.getItem(LAST_SCANNER);
  const id = startScanner(
    list.map((s) => s.id),
    picked,
    last,
  );
  const scanner = list.find((s) => s.id === id);
  const options = useQuery({
    queryKey: ['options', id],
    queryFn: () => api<Options>(`/scanners/${id}/options`),
    enabled: !!id,
  });
  const opts = options.data;
  const presets = scanner?.presets;
  // a choice made for another scanner (or not offered) falls back to this scanner's preset
  const dpi = opts && dpiChoice && opts.resolutions.includes(dpiChoice) ? dpiChoice : opts && startDpi(opts.resolutions, presets?.dpi ?? null);
  const mode = opts && opts.modes.includes(modeChoice) ? modeChoice : opts && startMode(opts.modes, presets?.mode ?? null);
  const colour = colourPick ?? colourChoice(presets?.auto_colour ?? null);
  const scan = useMutation({
    mutationFn: () => api<Job>('/scans', 'POST', {scanner_id: id, dpi, mode, auto_colour: colourValue(colour)}),
    onSuccess: (job) => setJobs((j) => [job.id, ...j]),
  });
  const error = scanners.error ?? options.error ?? scan.error;
  const pick = (next: string) => {
    setPicked(next);
    setDpi(undefined);
    setMode('');
    setColour(null);
    localStorage.setItem(LAST_SCANNER, next);
  };

  return (
    <section aria-labelledby="scan-title">
      <h2 id="scan-title">{t('scan.scanner')}</h2>
      {scanners.isPending ? (
        <p aria-busy="true">{t('app.loading')}</p>
      ) : list.length ? (
        <div className="row">
          <label>
            {t('scan.scanner')}
            <select value={id} onChange={(e) => pick(e.target.value)}>
              {list.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
          <Link href="/settings/scanners">{t('scan.manage')}</Link>
        </div>
      ) : (
        <p>
          {t('scan.noScanners')} <Link href="/settings/scanners">{t('scan.manage')}</Link>
        </p>
      )}
      {opts && (
        <>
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
          </div>
          <ColourSelect value={colour} onChange={setColour} />
          <div className="row">
            <button type="button" className="btn primary" disabled={scan.isPending} onClick={() => scan.mutate()}>
              {t('scan.start')}
            </button>
          </div>
        </>
      )}
      {opts && lossyOnly(opts.formats) && <p>{t('scan.lossy')}</p>}
      {opts && lowDpi(opts.resolutions) && <p>{t('scan.lowDpi')}</p>}
      {error && <p role="alert">{t(errorKey(errorCode(error)))}</p>}
      <ul className="jobs">
        {jobs.map((j) => (
          <JobLine key={j} id={j} label={t('scan.job')} onDone={onScanned} />
        ))}
      </ul>
    </section>
  );
}
