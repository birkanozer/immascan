'use client';
import {useMutation, useQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useState} from 'react';
import {ColourSelect} from '@/components/colour-select';
import {JobLine} from '@/components/job-line';
import {Link} from '@/i18n/navigation';
import type {Album} from '@/lib/albums';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {pathLabelKey, scanNote} from '@/lib/scanner-paths';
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

type Choices = {album: string; scanner: string; dpi?: number; mode: string; colour: ColourChoice | null};

/** Scan with one of the scanners added in Settings into `album`. Scanner, dpi, mode and colour
 * start from the album's presets, then the scanner's, and can be changed for this scan (a
 * change of album starts over). `onScanned` gets a scan job this panel saw finish. */
export function ScannerPanel({album, onScanned}: {album: Album; onScanned?: (job: Job) => void}) {
  const t = useTranslations();
  const scanners = useQuery({queryKey: ['scanners'], queryFn: () => api<Scanner[]>('/scanners')});
  const fresh: Choices = {album: album.id, scanner: '', mode: '', colour: null};
  const [stored, setChoices] = useState<Choices>(fresh);
  const choices = stored.album === album.id ? stored : fresh; // made for another album: start over
  const {scanner: picked, dpi: dpiChoice, mode: modeChoice, colour: colourPick} = choices;
  const choose = (change: Partial<Choices>) => setChoices({...choices, ...change});
  const setDpi = (dpi: number) => choose({dpi});
  const setMode = (mode: string) => choose({mode});
  const setColour = (colour: ColourChoice) => choose({colour});
  const [jobs, setJobs] = useState<string[]>([]);
  const list = scanners.data ?? [];
  const last = typeof window === 'undefined' ? null : localStorage.getItem(LAST_SCANNER);
  const ap = album.presets;
  const id = startScanner(
    list.map((s) => s.id),
    picked,
    last,
    ap.scanner_id,
  );
  const scanner = list.find((s) => s.id === id);
  const options = useQuery({
    queryKey: ['options', id],
    queryFn: () => api<Options>(`/scanners/${id}/options`),
    enabled: !!id,
  });
  const opts = options.data;
  const presets = scanner?.presets;
  // a choice made for another scanner (or not offered) falls back to the album's, then this
  // scanner's preset
  const dpi = opts && dpiChoice && opts.resolutions.includes(dpiChoice) ? dpiChoice : opts && startDpi(opts.resolutions, ap.dpi, presets?.dpi ?? null);
  const mode = opts && opts.modes.includes(modeChoice) ? modeChoice : opts && startMode(opts.modes, ap.mode, presets?.mode ?? null);
  const colour = colourPick ?? colourChoice(ap.auto_colour ?? presets?.auto_colour ?? null);
  const scan = useMutation({
    mutationFn: () => api<Job>('/scans', 'POST', {scanner_id: id, dpi, mode, auto_colour: colourValue(colour), album_id: album.id}),
    onSuccess: (job) => setJobs((j) => [job.id, ...j]),
  });
  const error = scanners.error ?? options.error ?? scan.error;
  // a scan that went another way than the scanner's first: which way, and why
  const note = (job: Job) => {
    if (job.status !== 'done') return null; // a failed run may carry an earlier attempt's meta
    const n = scanNote(job.payload, list.find((s) => s.id === job.payload?.scanner_id)?.paths[0]?.label);
    const name = (code: string) => {
      const key = pathLabelKey(code);
      return key ? t(key) : '';
    };
    return n && t('scan.pathNote', {used: name(n.used), failed: n.failed ? name(n.failed) : 'none', dpi: n.dpi ?? 'none'});
  };
  const pick = (next: string) => {
    setChoices({...fresh, scanner: next});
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
          <JobLine key={j} id={j} label={t('scan.job')} onDone={onScanned} note={note} />
        ))}
      </ul>
    </section>
  );
}
