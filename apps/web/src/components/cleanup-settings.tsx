'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useId} from 'react';
import {useConfirm} from '@/components/confirm';
import {Err} from '@/components/err';
import {api} from '@/lib/api';
import {Help} from '@/components/help';

type Policy = 'auto' | 'manual' | 'after_days';
type State = {policy: Policy; days: number; exported: number; scans: number};
const policies: Policy[] = ['auto', 'manual', 'after_days'];

/** Cleanup policy and "Clear exported"; used on the Export screen and in Settings. */
export function CleanupSettings() {
  const t = useTranslations('cleanup');
  const confirm = useConfirm();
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
      {confirm.dialog}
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
          <button
            type="button"
            className="btn danger"
            disabled={s.exported === 0 || clear.isPending}
            onClick={() => confirm.ask(t('confirm', {count: s.exported, scans: s.scans}), () => clear.mutate())}
          >
            {t('clear')}
          </button>
          {clear.isSuccess && <p role="status">{t('queued')}</p>}
        </>
      )}
      <Err error={error} />
    </section>
  );
}
