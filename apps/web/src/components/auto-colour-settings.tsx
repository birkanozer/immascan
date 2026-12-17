'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useId} from 'react';
import {api} from '@/lib/api';
import type {DefaultPreset, KeepTone} from '@/lib/colour';
import {errorCode, errorKey} from '@/lib/errors';
import {DefaultPresetSelect, KeepToneSelect} from './colour-select';
import {Help} from '@/components/help';

type AutoColour = {enabled: boolean; preset: DefaultPreset; keep_tone: KeepTone};

/** Settings: restore photos automatically with the preset picked per photo (default off). Applies to photos cut afterwards; a scan can override it. */
export function AutoColourSettings() {
  const t = useTranslations('autoColour');
  const tt = useTranslations('toneDefault');
  const te = useTranslations();
  const qc = useQueryClient();
  const helpId = useId();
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
      <div className="field">
        <div className="label-row">
          <label className="check">
            <input
              type="checkbox"
              checked={saved.data.enabled}
              disabled={save.isPending}
              aria-describedby={helpId}
              onChange={(e) => save.mutate({...saved.data, enabled: e.target.checked})}
            />
            {t('label')}
          </label>
          <Help id={helpId} text={t('help')} />
        </div>
      </div>
      <DefaultPresetSelect
        label={t('preset')}
        hint={t('presetHelp')}
        value={saved.data.preset}
        disabled={save.isPending}
        onChange={(preset) => save.mutate({...saved.data, preset: preset ?? 'auto'})}
      />
      <KeepToneSelect
        value={saved.data.keep_tone}
        hint={tt('hint')}
        disabled={save.isPending}
        onChange={(keep_tone) => save.mutate({...saved.data, keep_tone: keep_tone ?? 'preset'})}
      />
      {error && <p role="alert">{te(errorKey(errorCode(error)))}</p>}
    </section>
  );
}
