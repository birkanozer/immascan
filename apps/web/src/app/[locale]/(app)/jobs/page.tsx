'use client';
import {useInfiniteQuery, useMutation, useQueryClient} from '@tanstack/react-query';
import {useFormatter, useTranslations} from 'next-intl';
import {useId, useState} from 'react';
import {Err} from '@/components/err';
import {Link} from '@/i18n/navigation';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {JOB_KEY} from '@/lib/export';
import {type JobRow, jobsPath} from '@/lib/jobs';
import {jobActive, type JobStatus, type WorkerState} from '@/lib/scan';

const STATUSES: JobStatus[] = ['queued', 'running', 'done', 'failed']; // cancelled jobs are failed + error 'cancelled'

export default function Jobs() {
  const t = useTranslations();
  const format = useFormatter();
  const qc = useQueryClient();
  const statusId = useId();
  const kindId = useId();
  const [status, setStatus] = useState('');
  const [kind, setKind] = useState('');
  const kinds = Object.keys(t.raw('jobs.kinds') as Record<string, string>);
  const jobs = useInfiniteQuery({
    queryKey: ['jobs', 'page', status, kind], // under ['jobs']: every jobs invalidation refreshes it
    queryFn: ({pageParam}) => api<{items: JobRow[]; next_cursor: string | null; worker: WorkerState}>(jobsPath({status, kind, cursor: pageParam})),
    initialPageParam: '',
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: (q) => (q.state.data?.pages.some((p) => p.items.some((j) => jobActive(j.status))) ? 2000 : 15_000),
  });
  const retry = useMutation({
    mutationFn: (id: string) => api(`/jobs/${id}/retry`, 'POST'),
    onSettled: () => qc.invalidateQueries({queryKey: ['jobs']}),
  });
  const error = jobs.error ?? retry.error;
  const items = jobs.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section>
      <h1>{t('nav.jobs')}</h1>
      <div className="row">
        <div className="field">
          <label htmlFor={statusId}>{t('jobs.status')}</label>
          <select id={statusId} value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">{t('jobs.all')}</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {t(`jobs.statuses.${s}`)}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor={kindId}>{t('jobs.kind')}</label>
          <select id={kindId} value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="">{t('jobs.all')}</option>
            {kinds.map((k) => (
              <option key={k} value={k}>
                {t(`jobs.kinds.${k}`)}
              </option>
            ))}
          </select>
        </div>
      </div>
      <Err error={error} />
      {!jobs.error && retry.error && errorCode(retry.error) === 'nothing_to_retry' && (
        <p>
          <Link href="/export" onClick={() => sessionStorage.setItem(JOB_KEY, retry.variables)}>
            {t('jobs.toExport')}
          </Link>
        </p>
      )}
      {jobs.isSuccess && !items.length && <p>{t('jobs.empty')}</p>}
      {items.length > 0 && (
        <div className="scroll" role="region" tabIndex={0} aria-label={t('nav.jobs')}>
          <table>
            <thead>
              <tr>
                <th scope="col">{t('jobs.kind')}</th>
                <th scope="col">{t('jobs.status')}</th>
                <th scope="col">{t('jobs.created')}</th>
                <th scope="col">
                  <span className="sr-only">{t('jobs.actions')}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((j) => (
                <tr key={j.id}>
                  <td>{t.has(`jobs.kinds.${j.kind}`) ? t(`jobs.kinds.${j.kind}`) : j.kind}</td>
                  <td>
                    {j.status === 'failed' && j.error === 'cancelled' ? (
                      t('errors.cancelled') // cancelled is stored as failed + error 'cancelled'
                    ) : (
                      <>
                        {t(`job.${j.status}`)}
                        {j.status === 'running' && j.progress > 0 && <> {format.number(j.progress, {style: 'percent'})}</>}
                        {j.status === 'failed' && <> · {t(errorKey(j.error))}</>}
                      </>
                    )}
                  </td>
                  <td>{format.dateTime(new Date(j.created_at), {dateStyle: 'short', timeStyle: 'short'})}</td>
                  <td>
                    {j.status === 'failed' && j.error !== 'cancelled' && !j.kind.startsWith('scan_') && (
                      <button type="button" className="btn" disabled={retry.isPending} onClick={() => retry.mutate(j.id)}>
                        {t('jobs.retry')}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {jobs.hasNextPage && (
        <button type="button" className="btn more" disabled={jobs.isFetchingNextPage} onClick={() => jobs.fetchNextPage()}>
          {t('jobs.more')}
        </button>
      )}
    </section>
  );
}
