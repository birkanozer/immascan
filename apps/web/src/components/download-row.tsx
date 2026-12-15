'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useCallback, useEffect, useRef, useState} from 'react';
import {api, ApiError} from '@/lib/api';
import {
  type DownloadJob,
  formatProgress,
  hasActiveDownloads,
  progressPercent,
  visibleDownloads,
} from '@/lib/downloads';
import {errorKey} from '@/lib/errors';
import {jobActive} from '@/lib/scan';

/**
 * Poll `GET /api/jobs?kind=...` about once a second while any job is queued or running.
 * Invalidates `invalidateKey` when an active job finishes, and exposes `track` / `cancel`.
 */
export function useDownloadJobs(kind: 'tile_region' | 'geo_pack', invalidateKey: string) {
  const qc = useQueryClient();
  const [openedAt] = useState(() => Date.now());
  const [seenIds, setSeenIds] = useState<ReadonlySet<string>>(() => new Set());
  const activeRef = useRef<Set<string>>(new Set());

  const query = useQuery({
    queryKey: ['jobs', kind],
    queryFn: () => api<{items: DownloadJob[]}>(`/jobs?kind=${encodeURIComponent(kind)}&limit=50`),
    refetchInterval: (q) => (hasActiveDownloads(q.state.data?.items ?? []) ? 1000 : false),
  });

  const items = query.data?.items;
  const missing = items?.filter((j) => jobActive(j.status) && !seenIds.has(j.id));
  if (missing && missing.length > 0) {
    const next = new Set(seenIds);
    for (const j of missing) next.add(j.id);
    setSeenIds(next);
  }

  useEffect(() => {
    if (!items) return;
    let anyEnded = false;
    for (const j of items) {
      if (jobActive(j.status)) {
        activeRef.current.add(j.id);
      } else if (activeRef.current.has(j.id)) {
        activeRef.current.delete(j.id);
        anyEnded = true;
      }
    }
    if (anyEnded) void qc.invalidateQueries({queryKey: [invalidateKey]});
  }, [items, qc, invalidateKey]);

  const track = useCallback(
    (job: DownloadJob) => {
      if (jobActive(job.status)) activeRef.current.add(job.id);
      setSeenIds((prev) => (prev.has(job.id) ? prev : new Set(prev).add(job.id)));
      qc.setQueryData<{items: DownloadJob[]}>(['jobs', kind], (old) => {
        const prev = old?.items ?? [];
        return prev.some((j) => j.id === job.id) ? old : {items: [job, ...prev]};
      });
      void qc.invalidateQueries({queryKey: ['jobs', kind]});
    },
    [qc, kind],
  );

  const cancel = useMutation({
    mutationFn: async (id: string): Promise<DownloadJob | null> => {
      try {
        return await api<DownloadJob>(`/jobs/${id}/cancel`, 'POST');
      } catch (err) {
        if (err instanceof ApiError && err.status === 409 && err.code === 'job_already_finished') {
          return null;
        }
        throw err;
      }
    },
    onMutate: (id) => {
      setSeenIds((prev) => (prev.has(id) ? prev : new Set(prev).add(id)));
    },
    onSuccess: (updated) => {
      if (!updated) return;
      qc.setQueryData<{items: DownloadJob[]}>(['jobs', kind], (old) =>
        old ? {items: old.items.map((j) => (j.id === updated.id ? updated : j))} : old,
      );
    },
    onSettled: () => qc.invalidateQueries({queryKey: ['jobs', kind]}),
  });

  const rows = visibleDownloads(items ?? [], openedAt, seenIds);
  return {query, rows, track, cancel};
}

/** One active, cancelled or failed download row (shared by map regions and place packs). */
export function DownloadRow({
  job,
  label,
  detail,
  totalBytes,
  cancelling,
  onCancel,
}: {
  job: DownloadJob;
  label: string;
  detail?: string;
  totalBytes?: number | null;
  cancelling: boolean;
  onCancel: (id: string) => void;
}) {
  const t = useTranslations();
  const active = jobActive(job.status);
  const pct = progressPercent(job.progress);
  const text = formatProgress(job.progress, totalBytes);
  const fallbackName = t.has(`jobs.kinds.${job.kind}`) ? t(`jobs.kinds.${job.kind}`) : job.kind;
  const baseName = label.trim() || fallbackName;
  const fullName = detail ? `${baseName} (${detail})` : baseName;
  const cancelBtnRef = useRef<HTMLButtonElement>(null);
  const statusRef = useRef<HTMLSpanElement>(null);
  const focusStatusRef = useRef(false);
  useEffect(() => {
    if (!active && focusStatusRef.current) {
      focusStatusRef.current = false;
      const focused = document.activeElement;
      if (!focused || focused === document.body || focused === cancelBtnRef.current) {
        statusRef.current?.focus();
      }
    }
  }, [active]);
  return (
    <li className="download-row">
      <span className="download-title">
        <strong>{baseName}</strong>
        {detail ? (
          <>
            {' '}
            <small>{detail}</small>
          </>
        ) : null}
      </span>
      {active ? (
        <>
          <div className="download-progress">
            <div
              className="progress-bar"
              role="progressbar"
              aria-valuenow={pct}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-label={fullName}
            >
              <div className="progress-fill" style={{width: `${pct}%`}} />
            </div>
            <span className="download-meta">{job.status === 'queued' ? `${t('job.queued')} · ${text}` : text}</span>
          </div>
          <button
            ref={cancelBtnRef}
            type="button"
            className="btn btn-sm"
            aria-label={t('settings.maps.cancelDownload', {name: fullName})}
            disabled={cancelling}
            onFocus={() => {
              focusStatusRef.current = true;
            }}
            onBlur={(e) => {
              if (!cancelling && e.relatedTarget) focusStatusRef.current = false;
            }}
            onClick={() => {
              focusStatusRef.current = true;
              onCancel(job.id);
            }}
          >
            {t('app.cancel')}
          </button>
        </>
      ) : job.error === 'cancelled' ? (
        <span ref={statusRef} tabIndex={-1} className="download-meta" role="status">
          {t('errors.cancelled')}
        </span>
      ) : (
        <span ref={statusRef} tabIndex={-1} className="download-meta" role="alert">
          {t('job.failed')}: {t(errorKey(job.error))}
        </span>
      )}
    </li>
  );
}
