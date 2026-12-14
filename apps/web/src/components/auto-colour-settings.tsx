'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {api} from '@/lib/api';
import type {DefaultPreset} from '@/lib/colour';
import {errorCode, errorKey} from '@/lib/errors';
import {DefaultPresetSelect} from './colour-select';

type AutoColour = {enabled: boolean; preset: DefaultPreset};

/** Settings: restore photos automatically with the preset picked per photo (default off). Applies to photos cut afterwards; a scan can override it. */
export function AutoColourSettings() {
  const t = useTranslations('autoColour');
  const te = useTranslations();
  const qc = useQueryClient();
  const saved = useQuery({queryKey: ['auto-colour'], queryFn: () => api<AutoColour>('/settings/auto_colour')});
  const save = useMutation({
    mutationFn: (v: AutoColour) => api<AutoColour>('/settings/auto_colour', 'PUT', v), // sent whole
    onSuccess: (v) => qc.setQueryData(['auto-colour'], v),
  });
  if (!saved.data) return null;
  const error = saved.error ?? save.error;
  return (
    <section>
      <h2>{t('title')}</h2>
      <label className="check">
        <input type="checkbox" checked={saved.data.enabled} disabled={save.isPending} aria-describedby="auto-colour-help" onChange={(e) => save.mutate({...saved.data, enabled: e.target.checked})} />
        {t('label')}
      </label>
      <DefaultPresetSelect
        label={t('preset')}
        value={saved.data.preset}
        disabled={save.isPending}
        describedBy="auto-colour-preset-help"
        onChange={(preset) => save.mutate({...saved.data, preset: preset ?? 'auto'})}
      />
      <p>
        <small id="auto-colour-help">{t('help')}</small> <small id="auto-colour-preset-help">{t('presetHelp')}</small>
      </p>
      {error && <p role="alert">{te(errorKey(errorCode(error)))}</p>}
    </section>
  );
}
