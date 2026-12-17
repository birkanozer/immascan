'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useId} from 'react';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {Help} from '@/components/help';

type AutoDust = {enabled: boolean};

/** Settings: remove dust from newly cut photos automatically (default off), like automatic colour correction. */
export function AutoDustSettings() {
  const t = useTranslations('autoDust');
  const te = useTranslations();
  const qc = useQueryClient();
  const helpId = useId();
  const saved = useQuery({queryKey: ['auto-dust'], queryFn: () => api<AutoDust>('/settings/auto_dust')});
  const save = useMutation({
    mutationFn: (v: AutoDust) => api<AutoDust>('/settings/auto_dust', 'PUT', v),
    onSuccess: (v) => qc.setQueryData(['auto-dust'], v),
  });
  if (!saved.data) return null;
  const error = saved.error ?? save.error;
  return (
    <section>
      <h2>{t('title')}</h2>
      <div className="field">
        <div className="label-row">
          <label className="check">
            <input
              type="checkbox"
              checked={saved.data.enabled}
              disabled={save.isPending}
              aria-describedby={helpId}
              onChange={(e) => save.mutate({enabled: e.target.checked})}
            />
            {t('label')}
          </label>
          <Help id={helpId} text={t('help')} />
        </div>
      </div>
      {error && <p role="alert">{te(errorKey(errorCode(error)))}</p>}
    </section>
  );
}
