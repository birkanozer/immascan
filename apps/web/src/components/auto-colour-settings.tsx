'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';

/** Settings: correct faded photos automatically (default off). Applies to photos cut afterwards; a scan can override it. */
export function AutoColourSettings() {
  const t = useTranslations('autoColour');
  const te = useTranslations();
  const qc = useQueryClient();
  const saved = useQuery({queryKey: ['auto-colour'], queryFn: () => api<{enabled: boolean}>('/settings/auto_colour')});
  const save = useMutation({
    mutationFn: (enabled: boolean) => api<{enabled: boolean}>('/settings/auto_colour', 'PUT', {enabled}),
    onSuccess: (v) => qc.setQueryData(['auto-colour'], v),
  });
  if (!saved.data) return null;
  const error = saved.error ?? save.error;
  return (
    <section>
      <h2>{t('title')}</h2>
      <label className="check">
        <input type="checkbox" checked={saved.data.enabled} disabled={save.isPending} onChange={(e) => save.mutate(e.target.checked)} />
        {t('label')}
      </label>
      <p>
        <small>{t('help')}</small>
      </p>
      {error && <p role="alert">{te(errorKey(errorCode(error)))}</p>}
    </section>
  );
}
