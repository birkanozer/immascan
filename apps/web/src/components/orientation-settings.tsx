'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useFormatter, useTranslations} from 'next-intl';
import {Button} from 'primereact/button';
import {useId} from 'react';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {CHOICES, type Choice, decidedBy, formatMs, type OrientationState} from '@/lib/orientation';
import {type Job} from '@/lib/scan';
import {Help} from '@/components/help';
import {JobLine} from '@/components/job-line';

const KEY = ['orientation'];

/** Settings: which orientation model turns new photos, the benchmark that picks it, and a
 * re-run of that benchmark (a job). */
export function OrientationSettings() {
  const t = useTranslations('orientation');
  const te = useTranslations();
  const format = useFormatter();
  const qc = useQueryClient();
  const id = useId();
  const helpId = `${id}-help`;
  // polled while a benchmark waits or runs, so its numbers replace the progress line when it ends
  const state = useQuery({queryKey: KEY, queryFn: () => api<OrientationState>('/settings/orientation'), refetchInterval: (q) => (q.state.data?.job_id ? 2000 : false)});
  const save = useMutation({
    mutationFn: (choice: Choice) => api<OrientationState>('/settings/orientation', 'PUT', {choice}),
    onSuccess: (s) => qc.setQueryData(KEY, s),
  });
  const run = useMutation({
    mutationFn: () => api<Job>('/settings/orientation/benchmark', 'POST'),
    onSuccess: () => qc.invalidateQueries({queryKey: KEY}),
  });
  const s = state.data;
  if (!s) return null;
  const b = s.benchmark;
  const error = state.error ?? save.error ?? run.error;
  return (
    <section>
      <h2>{t('title')}</h2>
      <div className="field">
        <div className="label-row">
          <label htmlFor={id}>{t('label')}</label>
          <Help id={helpId} text={t('help')} />
        </div>
        <select id={id} aria-describedby={helpId} value={s.choice} disabled={save.isPending} onChange={(e) => save.mutate(e.target.value as Choice)}>
          {CHOICES.map((c) => (
            <option key={c} value={c} disabled={c === 'v2' && !s.v2_ready && s.choice !== 'v2'}>
              {c === 'v2' && !s.v2_ready ? t('v2Unavailable') : t(`choices.${c}`)}
            </option>
          ))}
        </select>
      </div>
      <p role="status">
        {t('inUse', {model: s.active})} {t(`decided.${decidedBy(s)}`)}
      </p>
      {!s.v2_ready && <p>{t('v2Missing')}</p>}
      {b ? (
        <>
          <p>{t('measured', {when: format.dateTime(new Date(b.measured_at), {dateStyle: 'medium', timeStyle: 'short'})})}</p>
          <ul>
            {(['v1', 'v2'] as const).map((m) => {
              const r = b[m];
              return <li key={m}>{r ? t('run', {model: m, time: formatMs(r.ms), correct: r.correct, total: r.photos ?? b.total}) : t('notRun', {model: m})}</li>;
            })}
          </ul>
        </>
      ) : (
        <p>{t('none')}</p>
      )}
      {s.failed && <p role="alert">{t('failed')}</p>}
      {s.job_id ? (
        <ul>
          <JobLine key={s.job_id} id={s.job_id} label={t('job')} />
        </ul>
      ) : (
        <Button type="button" label={t(b ? 'again' : 'first')} loading={run.isPending} onClick={() => run.mutate()} />
      )}
      {error && <p role="alert">{te(errorKey(errorCode(error)))}</p>}
    </section>
  );
}
