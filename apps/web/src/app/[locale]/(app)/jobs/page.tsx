'use client';
import {useMutation, useQueryClient} from '@tanstack/react-query';
import {useFormatter, useTranslations} from 'next-intl';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {useJobList} from '@/lib/jobs';

export default function Jobs() {
  const t = useTranslations();
  const format = useFormatter();
  const qc = useQueryClient();
  // shortcut: the newest 50 jobs only, add a "more" button on the API cursor when it matters
  const jobs = useJobList();
  const retry = useMutation({
    mutationFn: (id: string) => api(`/jobs/${id}/retry`, 'POST'),
    onSettled: () => qc.invalidateQueries({queryKey: ['jobs']}),
  });
  const error = jobs.error ?? retry.error;
  const items = jobs.data?.items ?? [];
  return (
    <section>
      <h1>{t('nav.jobs')}</h1>
      {error && <p role="alert">{t(errorKey(errorCode(error)))}</p>}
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
    </section>
  );
}
