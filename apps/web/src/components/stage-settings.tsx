'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useId, useState} from 'react';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {Help} from '@/components/help';

type Thresholds = {youth_from: number; adult_from: number};

/** Settings > General: the ages that split childhood, youth and adulthood (FR-32). */
export function StageSettings() {
  const t = useTranslations('stageSettings');
  const te = useTranslations();
  const qc = useQueryClient();
  const helpId = useId();
  const saved = useQuery({queryKey: ['stage-thresholds'], queryFn: () => api<Thresholds>('/settings/stage_thresholds')});
  const [draft, setDraft] = useState<{youth: string; adult: string} | null>(null);
  const save = useMutation({
    mutationFn: (v: Thresholds) => api<Thresholds>('/settings/stage_thresholds', 'PUT', v),
    onSuccess: (v) => {
      qc.setQueryData(['stage-thresholds'], v);
      setDraft(null);
    },
  });
  if (!saved.data) return null;
  const form = draft ?? {youth: String(saved.data.youth_from), adult: String(saved.data.adult_from)};
  const error = saved.error ?? save.error;
  return (
    <section>
      <div className="label-row">
        <h2>{t('title')}</h2>
        <Help id={helpId} text={t('text')} />
      </div>
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate({youth_from: Number(form.youth), adult_from: Number(form.adult)});
        }}
      >
        <label>
          {t('youth')}
          <input
            type="number"
            min={1}
            max={100}
            required
            value={form.youth}
            aria-describedby={helpId}
            onChange={(e) => setDraft({...form, youth: e.target.value})}
          />
        </label>
        <label>
          {t('adult')}
          <input
            type="number"
            min={2}
            max={120}
            required
            value={form.adult}
            aria-describedby={helpId}
            onChange={(e) => setDraft({...form, adult: e.target.value})}
          />
        </label>
        <button type="submit" className="btn" disabled={save.isPending}>
          {t('save')}
        </button>
      </form>
      {save.isSuccess && <p role="status">{t('saved')}</p>}
      {error && <p role="alert">{te(errorKey(errorCode(error)))}</p>}
    </section>
  );
}
