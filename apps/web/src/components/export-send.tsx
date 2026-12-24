'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useState, useSyncExternalStore} from 'react';
import {Err} from '@/components/err';
import {api} from '@/lib/api';
import {errorKey} from '@/lib/errors';
import {useAlbums} from '@/lib/albums';
import {canRetry, inFlight, JOB_KEY, onlyHeld, type SendSummary, summary} from '@/lib/export';
import {useAlbumName} from './album-picker';
import {useDiscText} from './disc-text';
import {useTargets} from './export-targets';

type Candidate = {
  id: string;
  index: number;
  status: string;
  date_from: string | null;
  date_text: string | null;
  place_name: string | null;
  digital: boolean; // from a disc
  media: 'photo' | 'video';
  looking: boolean; // faces are still looked for in it
};

const SHOWN = 200; // photos listed before "Show all"

const subscribeJob = (cb: () => void) => {
  window.addEventListener(JOB_KEY, cb);
  return () => window.removeEventListener(JOB_KEY, cb);
};

export function ExportSend() {
  const t = useTranslations();
  const qc = useQueryClient();
  const targets = useTargets();
  const albums = useAlbums();
  const albumName = useAlbumName();
  const {things} = useDiscText();
  const [album, setAlbum] = useState(''); // '': of all albums
  const [all, setAll] = useState(false);
  const candidates = useQuery({
    queryKey: ['candidates', album],
    queryFn: () => api<Candidate[]>(`/exports/candidates${album && `?album=${album}`}`),
    refetchInterval: (q) => (q.state.data?.some((c) => c.looking) ? 10_000 : false), // the note about faces goes when they are found
  });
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
  const chosen = list.filter((c) => selected.has(c.id));
  const videos = chosen.filter((c) => c.media === 'video');
  const looking = videos.filter((c) => c.looking).length;
  const target = targetId || targets.data?.[0]?.id || '';
  const label = (c: Candidate) =>
    `${c.date_text ?? c.date_from ?? t('export.undated')} · ${c.place_name ?? ''} #${c.index + 1}${c.media === 'video' ? ` · ${t('export.video')}` : ''}`;

  const start = useMutation({
    mutationFn: () =>
      api<{job_id: string}>('/exports', 'POST', {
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
    queryFn: () => api<{status: string; error: string | null}>(`/jobs/${jobId}`),
    refetchInterval: (q) => (q.state.data?.status === 'queued' || q.state.data?.status === 'running' ? 2000 : false),
  });
  const active = !job.isError && (!job.data || job.data.status === 'queued' || job.data.status === 'running');
  const progress = useQuery({
    queryKey: ['exports', jobId],
    enabled: jobId !== null,
    queryFn: () => api<SendSummary>(`/exports/summary?job_id=${jobId}`),
    refetchInterval: (q) => (active || inFlight(q.state.data) ? 2000 : false),
  });
  const retry = useMutation({
    mutationFn: (path: string) => api(`${path}/retry`, 'POST'), // of the job, or one video that waits for the user
    onSettled: () => {
      qc.invalidateQueries({queryKey: ['job', jobId]}); // refused: another tab was first; else queued again: both lists poll until it is done
      qc.invalidateQueries({queryKey: ['exports', jobId]});
    },
  });
  const sent = progress.data;
  const count = sent && summary(sent);

  return (
    <section>
      <h2>{t('export.photos')}</h2>
      {albums.data && albums.data.length > 1 && (
        <label>
          {t('albums.album')}
          <select
            value={album}
            onChange={(e) => {
              setAlbum(e.target.value);
              setPicked(null); // only photos in the list are sent
              setAll(false);
            }}
          >
            <option value="">{t('export.allAlbums')}</option>
            {albums.data.map((a) => (
              <option key={a.id} value={a.id}>
                {albumName(a)}
              </option>
            ))}
          </select>
        </label>
      )}
      <Err error={candidates.error} />
      {candidates.data && list.length === 0 && <p>{t('export.noPhotos')}</p>}
      <ul>
        {(all ? list : list.slice(0, SHOWN)).map((c) => (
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
      {!all && list.length > SHOWN && (
        <button type="button" className="btn" onClick={() => setAll(true)}>
          {t('export.showAll', {count: list.length})}
        </button>
      )}
      <p aria-live="polite">{t('export.picked', things(chosen.length - videos.length, videos.length))}</p>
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
      {videos.length > 0 && <p className="hint">{t('export.videos')}</p>}
      {looking > 0 && <p className="hint">{t('export.looking', {count: looking})}</p>}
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
      {stripFaces && videos.length > 0 && <p className="hint">{t('export.stripVideos')}</p>}
      {chosen.some((c) => c.digital && c.media !== 'video') && <p className="hint">{t('export.originals')}</p>}
      <Err error={start.error} />
      <button type="button" className="btn primary" disabled={!target || selected.size === 0 || start.isPending} onClick={() => start.mutate()}>
        {t('export.send')}
      </button>
      <Err error={retry.error} />
      {jobId && sent && count && (
        <div>
          <h3>{t('export.progress')}</h3>
          <progress aria-label={t('export.progress')} value={count.done + count.failed} max={count.total} />
          <p aria-live="polite">{t('export.summary', count)}</p>
          {sent.errors.length > 0 && (
            <ul>
              {sent.errors.map((r) => {
                const c = list.find((x) => x.id === r.photo_id);
                return (
                  <li key={r.id}>
                    <span id={r.id}>
                      {c ? label(c) : r.photo_id}: {t('export.status.failed')} ({t(errorKey(r.error))})
                    </span>{' '}
                    {r.error === 'old_file_left' && <code>{r.remote_ref}</code>} <small>{t('export.attempts', {count: r.attempts})}</small>{' '}
                    {r.error === 'video_keeps_data' && (
                      <button type="button" className="btn btn-sm" aria-describedby={r.id} disabled={active || retry.isPending} onClick={() => retry.mutate(`/exports/${r.id}`)}>
                        {t('export.sendOriginal')}
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
          {count.failed > sent.errors.length && <p>{t('export.moreFailed', {count: count.failed - sent.errors.length})}</p>}
          {sent.held > 0 && <p>{t('export.held', {count: sent.held})}</p>}
          {job.data?.error !== 'export_failed' && <Err error={job.data?.error} />}
          {canRetry(job.data) && !onlyHeld(sent) && (
            <button type="button" className="btn" disabled={retry.isPending} onClick={() => retry.mutate(`/jobs/${jobId}`)}>
              {t('export.retry')}
            </button>
          )}
        </div>
      )}
    </section>
  );
}
