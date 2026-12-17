'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {Button} from 'primereact/button';
import {ConfirmDialog, confirmDialog} from 'primereact/confirmdialog';
import {useId} from 'react';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {Help} from '@/components/help';

type Policy = 'auto' | 'manual' | 'after_days';
type State = {policy: Policy; days: number; exported: number; scans: number};
const policies: Policy[] = ['auto', 'manual', 'after_days'];

/** Cleanup policy and "Clear exported"; used on the Export screen and in Settings. */
export function CleanupSettings() {
  const t = useTranslations('cleanup');
  const te = useTranslations();
  const qc = useQueryClient();
  const id = useId();
  const policyId = `${id}-policy`;
  const keepsId = `${id}-keeps`;
  const state = useQuery({queryKey: ['cleanup'], queryFn: () => api<State>('/cleanup')});
  const save = useMutation({
    mutationFn: (body: Partial<State>) => api<State>('/cleanup', 'PATCH', body),
    onSuccess: (s) => qc.setQueryData(['cleanup'], s),
  });
  const clear = useMutation({
    mutationFn: () => api('/cleanup', 'POST'),
    onSuccess: () => qc.invalidateQueries({queryKey: ['cleanup']}),
  });
  const s = state.data;
  const error = save.error ?? clear.error ?? state.error;
  return (
    <section>
      <ConfirmDialog group="cleanup" />
      <h2>{t('title')}</h2>
      {s && (
        <>
          <div className="field">
            <div className="label-row">
              <label htmlFor={policyId}>{t('policy')}</label>
              <Help id={keepsId} text={t('keeps')} />
            </div>
            <select
              id={policyId}
              aria-describedby={keepsId}
              value={s.policy}
              onChange={(e) => save.mutate({policy: e.target.value as Policy})}
            >
              {policies.map((p) => (
                <option key={p} value={p}>
                  {t(`policies.${p}`)}
                </option>
              ))}
            </select>
          </div>
          {s.policy === 'after_days' && (
            <label>
              {t('days')}
              <input
                type="number"
                min={1}
                max={3650}
                defaultValue={s.days}
                onBlur={(e) => e.target.value && Number(e.target.value) !== s.days && save.mutate({days: Number(e.target.value)})}
              />
            </label>
          )}
          <p>{t('waiting', {count: s.exported})}</p>
          <Button type="button" label={t('clear')} disabled={s.exported === 0} loading={clear.isPending} onClick={() =>
              confirmDialog({
                group: 'cleanup',
                message: t('confirm', {count: s.exported, scans: s.scans}),
                acceptLabel: te('app.confirm'),
                rejectLabel: te('app.cancel'),
                acceptClassName: 'p-button-danger',
                accept: () => clear.mutate(),
              })
            }
          />
          {clear.isSuccess && <p role="status">{t('queued')}</p>}
        </>
      )}
      {error && <p role="alert">{te(errorKey(errorCode(error)))}</p>}
    </section>
  );
}
