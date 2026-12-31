'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useEffect, useRef, useState} from 'react';
import {ColourSelect} from '@/components/colour-select';
import {Err} from '@/components/err';
import {FormatSelect} from '@/components/format-select';
import {JobLine} from '@/components/job-line';
import {Link} from '@/i18n/navigation';
import {type Album, effectiveFormat, type ExportFormat} from '@/lib/albums';
import {api} from '@/lib/api';
import {blocksScan, type Connection, connectionState, type PathLabel, pathLabelKey, scanNote} from '@/lib/scanner-paths';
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

type Choices = {album: string; scanner: string; dpi?: number; mode: string; colour: ColourChoice | null; format: ExportFormat | null};

/** Scan with one of the scanners added in Settings into `album`. Scanner, dpi, mode, colour and
 * output format start from the album's presets, then the scanner's, and can be changed for this scan (a
 * change of album starts over). `onScanned` gets a scan job this panel saw finish. */
export function ScannerPanel({album, onScanned}: {album: Album; onScanned?: (job: Job) => void}) {
  const t = useTranslations();
  const qc = useQueryClient();
  const scanners = useQuery({queryKey: ['scanners'], queryFn: () => api<Scanner[]>('/scanners')});
  const fresh: Choices = {album: album.id, scanner: '', mode: '', colour: null, format: null};
  const [stored, setChoices] = useState<Choices>(fresh);
  const choices = stored.album === album.id ? stored : fresh; // made for another album: start over
  const {scanner: picked, dpi: dpiChoice, mode: modeChoice, colour: colourPick, format} = choices;
  const choose = (change: Partial<Choices>) => setChoices({...choices, ...change});
  const setDpi = (dpi: number) => choose({dpi});
  const setMode = (mode: string) => choose({mode});
  const setColour = (colour: ColourChoice) => choose({colour});
  const [jobs, setJobs] = useState<string[]>([]);
  const [ended, setEnded] = useState<string[]>([]);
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
  // checked live, after the options so that two device listings never run at once
  const connection = useQuery({
    queryKey: ['connection', id],
    queryFn: () => api<Connection>(`/scanners/${id}/connection`),
    enabled: !!id && options.isFetchedAfterMount,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  // not `options.isFetching`: it refetches on window focus, which checks no connection
  const checking = !options.isFetchedAfterMount || connection.isFetching || !connection.isFetched;
  // a failed re-check keeps the old data: it is not current
  const conn = checking || connection.isError ? undefined : connection.data;
  const state = conn && connectionState(conn);
  const checkAgain = async () => {
    await options.refetch();
    await connection.refetch();
  };
  const presets = scanner?.presets;
  // a choice made for another scanner (or not offered) falls back to the album's, then this
  // scanner's preset
  const dpi = opts && dpiChoice && opts.resolutions.includes(dpiChoice) ? dpiChoice : opts && startDpi(opts.resolutions, ap.dpi, presets?.dpi ?? null);
  const mode = opts && opts.modes.includes(modeChoice) ? modeChoice : opts && startMode(opts.modes, ap.mode, presets?.mode ?? null);
  const colour = colourPick ?? colourChoice(ap.auto_colour ?? presets?.auto_colour ?? null);
  const scan = useMutation({
    mutationFn: () => api<Job>('/scans', 'POST', {scanner_id: id, dpi, mode, auto_colour: colourValue(colour), export_format: format, album_id: album.id}),
    onSuccess: (job) => setJobs((j) => [job.id, ...j]),
  });
  const running = scan.isPending || jobs.some((j) => !ended.includes(j));
  // check again once the last scan is over (or was refused), never while one is queued or running
  const ran = useRef(false);
  useEffect(() => {
    if (!running && ran.current) void qc.invalidateQueries({queryKey: ['connection']});
    ran.current = running;
  }, [running, qc]);
  const wanted = effectiveFormat(format, ap.export_format);
  const error = scanners.error ?? options.error ?? scan.error ?? connection.error;
  const name = (code: PathLabel) => {
    const key = pathLabelKey(code);
    return key ? t(key) : '';
  };
  const names = (codes: PathLabel[]) => codes.map(name).join(', ');
  // which way a finished scan went, and the one that failed before it
  const note = (job: Job) => {
    if (job.status !== 'done') return null; // a failed run may carry an earlier attempt's meta
    const n = scanNote(job.payload, list.find((s) => s.id === job.payload?.scanner_id)?.paths[0]?.label);
    return n && t('scan.pathNote', {used: name(n.used), failed: n.failed ? name(n.failed) : 'none', dpi: n.dpi ?? 'none'});
  };
  const pick = (next: string) => {
    setChoices({...fresh, scanner: next, format}); // the format is of the file, not of the scanner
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
      {id && (
        <div className="row">
          <div role="status">
            {checking ? (
              <p aria-busy="true">{t('scan.connection.checking')}</p>
            ) : !state ? null : state.kind === 'none' ? (
              <p>{t('scan.connection.none', {ways: names(state.missed)})}</p>
            ) : state.kind === 'ok' ? (
              <p>{t('scan.connection.ok', {way: name(state.way), quality: state.quality})}</p>
            ) : (
              <p>
                <strong>{t('scan.connection.warning')}</strong>{' '}
                {t('scan.connection.fallback', {missed: names(state.missed), count: state.missed.length, way: name(state.way), quality: state.quality})}
              </p>
            )}
            {blocksScan(conn, wanted) && (
              <p>
                <strong>{t('scan.connection.warning')}</strong> {t('scan.connection.blocked', {format: wanted.toUpperCase()})}
              </p>
            )}
          </div>
          <button type="button" className="btn btn-sm" disabled={checking || options.isFetching || running} onClick={() => void checkAgain()}>
            {t('scan.connection.again')}
          </button>
        </div>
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
          <FormatSelect
            follow={t('scan.formatFollow', {format: effectiveFormat(null, ap.export_format).toUpperCase()})}
            value={format}
            onChange={(f) => choose({format: f})}
            hint={t('scan.formatHint')}
          />
          <div className="row">
            <button type="button" className="btn primary" disabled={scan.isPending} onClick={() => scan.mutate()}>
              {t('scan.start')}
            </button>
          </div>
        </>
      )}
      {opts && lossyOnly(opts.formats) && connection.data?.lossless_way === false && <p>{t('scan.lossy')}</p>}
      {opts && lowDpi(opts.resolutions) && <p>{t('scan.lowDpi')}</p>}
      <Err error={error} />
      <ul className="jobs">
        {jobs.map((j) => (
          <JobLine
            key={j}
            id={j}
            label={t('scan.job')}
            onDone={onScanned}
            onEnd={() => setEnded((e) => [...e, j])}
            note={note}
          />
        ))}
      </ul>
    </section>
  );
}
