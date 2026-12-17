'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {Button} from 'primereact/button';
import {useState, useSyncExternalStore} from 'react';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {ExportRow, inFlight, summary} from '@/lib/export';
import {useTargets} from './export-targets';

type Candidate = {
  id: string;
  index: number;
  status: string;
  date_from: string | null;
  date_text: string | null;
  place_name: string | null;
};
type Row = ExportRow & {attempts: number; error: string | null};
type Started = {job_id: string; exports: Row[]};

const JOB_KEY = 'export-job';
const subscribeJob = (cb: () => void) => {
  window.addEventListener(JOB_KEY, cb);
  return () => window.removeEventListener(JOB_KEY, cb);
};

export function ExportSend() {
  const t = useTranslations();
  const qc = useQueryClient();
  const targets = useTargets();
  const candidates = useQuery({queryKey: ['candidates'], queryFn: () => api<Candidate[]>('/exports/candidates')});
  const [picked, setPicked] = useState<Set<string> | null>(null); // null: the ready ones
  const [targetId, setTargetId] = useState('');
  const [format, setFormat] = useState<'jpeg' | 'tiff'>('jpeg');
  const [quality, setQuality] = useState('');
  const [includeMaster, setIncludeMaster] = useState(false);
  const [stripFaces, setStripFaces] = useState(false);
  // the running job survives a reload (and the server render sees none)
  const jobId = useSyncExternalStore(subscribeJob, () => sessionStorage.getItem(JOB_KEY), () => null);

  const list = candidates.data ?? [];
  const selected = picked ?? new Set(list.filter((c) => c.status === 'ready').map((c) => c.id));
  const target = targetId || targets.data?.[0]?.id || '';
  const label = (c: Candidate) =>
    `${c.date_text ?? c.date_from ?? t('export.undated')} · ${c.place_name ?? ''} #${c.index + 1}`;

  const start = useMutation({
    mutationFn: () =>
      api<Started>('/exports', 'POST', {
        photo_ids: [...selected],
        target_id: target,
        options: {
          format,
          jpeg_quality: format === 'jpeg' && quality ? Number(quality) : null,
          include_master: includeMaster,
          strip_faces: stripFaces,
        },
      }),
    onSuccess: (r) => {
      sessionStorage.setItem(JOB_KEY, r.job_id);
      window.dispatchEvent(new Event(JOB_KEY));
    },
  });
  const job = useQuery({
    queryKey: ['job', jobId],
    enabled: jobId !== null,
    queryFn: () => api<{status: string}>(`/jobs/${jobId}`),
    refetchInterval: (q) => (q.state.data?.status === 'queued' || q.state.data?.status === 'running' ? 2000 : false),
  });
  const active = !job.isError && (!job.data || job.data.status === 'queued' || job.data.status === 'running');
  const progress = useQuery({
    queryKey: ['exports', jobId],
    enabled: jobId !== null,
    queryFn: async () => (await api<{items: Row[]}>(`/exports?limit=2000&job_id=${jobId}`)).items,
    refetchInterval: (q) => (active || inFlight(q.state.data ?? []) ? 2000 : false),
  });
  const retry = useMutation({
    mutationFn: (id: string) => api(`/jobs/${id}/retry`, 'POST'),
    onSuccess: () => {
      qc.invalidateQueries({queryKey: ['job', jobId]}); // queued again: both lists poll until it is done
      qc.invalidateQueries({queryKey: ['exports', jobId]});
    },
  });
  const rows = progress.data ?? [];
  const count = summary(rows);

  return (
    <section>
      <h2>{t('export.photos')}</h2>
      {list.length === 0 && <p>{t('export.noPhotos')}</p>}
      <ul>
        {list.map((c) => (
          <li key={c.id}>
            <label>
              <span>
                <input
                  type="checkbox"
                  checked={selected.has(c.id)}
                  onChange={(e) => {
                    const next = new Set(selected);
                    if (e.target.checked) next.add(c.id);
                    else next.delete(c.id);
                    setPicked(next);
                  }}
                />{' '}
                {label(c)} {c.status === 'exported' && <small>({t('export.exportedBefore')})</small>}
              </span>
            </label>
          </li>
        ))}
      </ul>
      <h3>{t('export.options')}</h3>
      <label>
        {t('export.target')}
        <select value={target} onChange={(e) => setTargetId(e.target.value)}>
          {targets.data?.map((x) => (
            <option key={x.id} value={x.id}>
              {x.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        {t('export.format')}
        <select value={format} onChange={(e) => setFormat(e.target.value as 'jpeg' | 'tiff')}>
          {(['jpeg', 'tiff'] as const).map((f) => (
            <option key={f} value={f}>
              {t(`export.formats.${f}`)}
            </option>
          ))}
        </select>
      </label>
      {format === 'jpeg' && (
        <label>
          {t('export.quality')}
          <input type="number" min={1} max={100} value={quality} placeholder="90" onChange={(e) => setQuality(e.target.value)} />
        </label>
      )}
      <label>
        <span>
          <input type="checkbox" checked={includeMaster} onChange={(e) => setIncludeMaster(e.target.checked)} />{' '}
          {t('export.includeMaster')}
        </span>
      </label>
      <label>
        <span>
          <input type="checkbox" checked={stripFaces} onChange={(e) => setStripFaces(e.target.checked)} />{' '}
          {t('export.stripFaces')}
        </span>
      </label>
      {start.isError && <p role="alert">{t(errorKey(errorCode(start.error)))}</p>}
      <Button
        type="button"
        label={t('export.send')}
        loading={start.isPending}
        disabled={!target || selected.size === 0}
        onClick={() => start.mutate()}
      />
      {retry.isError && <p role="alert">{t(errorKey(errorCode(retry.error)))}</p>}
      {jobId && (
        <div>
          <h3>{t('export.progress')}</h3>
          {rows.length === 0 && job.data?.status === 'done' ? (
            <p role="status">{t('export.cleaned')}</p>
          ) : (
            <>
              <p aria-live="polite">{t('export.summary', count)}</p>
              <ul>
                {rows.map((r) => {
                  const c = list.find((x) => x.id === r.photo_id);
                  return (
                    <li key={r.id}>
                      {c ? label(c) : r.photo_id}: {t(`export.status.${r.status}`)}
                      {r.error && <span> ({t(errorKey(r.error))})</span>}{' '}
                      <small>{t('export.attempts', {count: r.attempts})}</small>
                    </li>
                  );
                })}
              </ul>
            </>
          )}
          {count.failed > 0 && !active && !inFlight(rows) && (
            <Button type="button" label={t('export.retry')} loading={retry.isPending} onClick={() => retry.mutate(jobId)} />
          )}
        </div>
      )}
    </section>
  );
}
