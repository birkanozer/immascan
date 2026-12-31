'use client';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useEffect, useRef} from 'react';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {type Job, jobActive} from '@/lib/scan';

/** One job, polled until it ends; a finished job refreshes the scans list. `onDone` runs once
 * when this line sees the job go from queued or running to done (not for one done already);
 * `onEnd` once when it is over in any way (done, failed, or not readable). */
export function JobLine({
  id,
  label,
  onDone,
  onEnd,
  note,
}: {
  id: string;
  label: string;
  onDone?: (job: Job) => void;
  onEnd?: () => void;
  note?: (job: Job) => string | null;
}) {
  const t = useTranslations();
  const qc = useQueryClient();
  const job = useQuery({
    queryKey: ['job', id],
    queryFn: () => api<Job>(`/jobs/${id}`),
    refetchInterval: (q) => (q.state.data && !jobActive(q.state.data.status) ? false : 1000),
  });
  const status = job.data?.status;
  const wasActive = useRef(false);
  const done = useRef(onDone);
  const end = useRef(onEnd);
  useEffect(() => {
    done.current = onDone;
    end.current = onEnd;
  });
  // a failed poll of a known job is not its end
  const over = (job.isError && !job.data) || (!!status && !jobActive(status));
  useEffect(() => {
    if (over) end.current?.();
  }, [over]);
  useEffect(() => {
    if (status && jobActive(status)) wasActive.current = true;
    if (status !== 'done') return;
    void qc.invalidateQueries({queryKey: ['scans']});
    if (wasActive.current && job.data) {
      wasActive.current = false;
      done.current?.(job.data);
    }
  }, [status, qc, job.data]);

  return (
    <li>
      <span>{label} </span>
      {job.isError ? (
        <span role="alert">{t(errorKey(errorCode(job.error)))}</span>
      ) : status === 'failed' ? (
        <span role="alert">
          {t('job.failed')}: {t(errorKey(job.data?.error))}
        </span>
      ) : (
        <>
          {/* indeterminate until the handler reports (single-step kinds never do) */}
          <progress aria-label={label} {...(status === 'done' ? {value: 1, max: 1} : status === 'running' && job.data?.progress ? {value: job.data.progress, max: 1} : {})} />{' '}
          <span role="status">{t(`job.${status ?? 'queued'}`)}</span>
          {status === 'done' && job.data && note?.(job.data) && (
            <small className="hint" role="status">
              {note(job.data)}
            </small>
          )}
        </>
      )}
    </li>
  );
}
