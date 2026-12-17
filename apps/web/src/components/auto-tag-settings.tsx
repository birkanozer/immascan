'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useId, useState} from 'react';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {percent} from '@/lib/faces';
import {Help} from '@/components/help';

type AutoTag = {enabled: boolean; bar: number; default_bar: number; min_bar: number};

/** Settings > General: tag faces automatically when the best match reaches the bar (percent,
 * like the suggestions); the default is the "likely" bar. */
export function AutoTagSettings() {
  const t = useTranslations('autoTag');
  const te = useTranslations();
  const qc = useQueryClient();
  const id = useId();
  const barId = `${id}-bar`;
  const barHelpId = `${id}-bar-help`;
  const saved = useQuery({queryKey: ['auto-tag'], queryFn: () => api<AutoTag>('/settings/auto_tag')});
  const [draft, setDraft] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (v: {enabled: boolean; bar: number}) => api<AutoTag>('/settings/auto_tag', 'PUT', v),
    onSuccess: (v) => {
      qc.setQueryData(['auto-tag'], v);
      setDraft(null);
    },
  });
  if (!saved.data) return saved.error ? <p role="alert">{te(errorKey(errorCode(saved.error)))}</p> : null;
  const s = saved.data;
  const min = Math.ceil(s.min_bar * 100);
  return (
    <section>
      <h2>{t('title')}</h2>
      <p>{t('text')}</p>
      <label className="check">
        <input type="checkbox" checked={s.enabled} disabled={save.isPending} onChange={(e) => save.mutate({enabled: e.target.checked, bar: s.bar})} />
        {t('enabled')}
      </label>
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          if (draft !== null) save.mutate({enabled: s.enabled, bar: Number(draft) / 100});
        }}
      >
        <div className="field">
          <div className="label-row">
            <label htmlFor={barId}>{t('bar')}</label>
            <Help id={barHelpId} text={t('help', {default: percent(s.default_bar), min})} />
          </div>
          <input
            id={barId}
            type="number"
            min={min}
            max={100}
            required
            value={draft ?? String(percent(s.bar))}
            aria-describedby={barHelpId}
            onChange={(e) => setDraft(e.target.value)}
          />
        </div>
        <button type="submit" className="btn" disabled={save.isPending || draft === null}>
          {t('save')}
        </button>
      </form>
      {save.isSuccess && <p role="status">{t('saved')}</p>}
      {save.error && <p role="alert">{te(errorKey(errorCode(save.error)))}</p>}
    </section>
  );
}
