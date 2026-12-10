'use client';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useEffect} from 'react';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {type Job, jobActive} from '@/lib/scan';

/** One job, polled until it ends; a finished job refreshes the scans list. */
export function JobLine({id, label}: {id: string; label: string}) {
  const t = useTranslations();
  const qc = useQueryClient();
  const job = useQuery({
    queryKey: ['job', id],
    queryFn: () => api<Job>(`/jobs/${id}`),
    refetchInterval: (q) => (q.state.data && !jobActive(q.state.data.status) ? false : 1000),
  });
  const status = job.data?.status;
  useEffect(() => {
    if (status === 'done') void qc.invalidateQueries({queryKey: ['scans']});
  }, [status, qc]);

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
          {/* no value while active: progress only jumps from 0 to 1 */}
          <progress aria-label={label} {...(status === 'done' ? {value: 1, max: 1} : {})} />{' '}
          <span role="status">{t(`job.${status ?? 'queued'}`)}</span>
        </>
      )}
    </li>
  );
}
