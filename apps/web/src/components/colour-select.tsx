'use client';
import {useTranslations} from 'next-intl';
import {useId} from 'react';
import {type DefaultPreset, KEEP_TONES, type KeepTone, PRESETS} from '@/lib/colour';
import type {ColourChoice} from '@/lib/scan';
import {Help} from './help';

/** Automatic colour correction for one scan, import or scanner preset: follow the setting, on or off. */
export function ColourSelect({value, onChange, label}: {value: ColourChoice; onChange: (c: ColourChoice) => void; label?: string}) {
  const t = useTranslations('scan');
  return (
    <label>
      {label ?? t('colour')}
      <select value={value} onChange={(e) => onChange(e.target.value as ColourChoice)}>
        <option value="">{t('colourFollow')}</option>
        <option value="true">{t('colourOn')}</option>
        <option value="false">{t('colourOff')}</option>
      </select>
    </label>
  );
}

/** The restoration preset new photos start from: picked per photo ("auto") or a fixed one;
 * with `follow`, also "not set" (an album that follows the global setting, value null). */
export function DefaultPresetSelect({
  value,
  onChange,
  label,
  follow,
  disabled,
  hint,
}: {
  value: DefaultPreset | null;
  onChange: (p: DefaultPreset | null) => void;
  label: string;
  follow?: string;
  disabled?: boolean;
  hint?: string;
}) {
  const t = useTranslations('restore');
  const id = useId();
  const hintId = `${id}-hint`;
  return (
    <div className="field">
      <div className="label-row">
        <label htmlFor={id}>{label}</label>
        {hint && <Help id={hintId} text={hint} />}
      </div>
      <select
        id={id}
        value={value ?? ''}
        disabled={disabled}
        aria-describedby={hint ? hintId : undefined}
        onChange={(e) => onChange((e.target.value || null) as DefaultPreset | null)}
      >
        {follow && <option value="">{follow}</option>}
        <option value="auto">{t('presetAuto')}</option>
        {PRESETS.map((p) => (
          <option key={p} value={p}>
            {t(`preset_${p}`)}
          </option>
        ))}
      </select>
    </div>
  );
}

/** Whether new photos keep their print's tone; with `follow`, also "not set" (an album, value null). */
export function KeepToneSelect({
  value,
  onChange,
  follow,
  disabled,
  hint,
}: {
  value: KeepTone | null;
  onChange: (v: KeepTone | null) => void;
  follow?: string;
  disabled?: boolean;
  hint?: string;
}) {
  const t = useTranslations('toneDefault');
  const id = useId();
  const hintId = `${id}-hint`;
  return (
    <div className="field">
      <div className="label-row">
        <label htmlFor={id}>{t('label')}</label>
        {hint && <Help id={hintId} text={hint} />}
      </div>
      <select
        id={id}
        value={value ?? ''}
        disabled={disabled}
        aria-describedby={hint ? hintId : undefined}
        onChange={(e) => onChange((e.target.value || null) as KeepTone | null)}
      >
        {follow && <option value="">{follow}</option>}
        {KEEP_TONES.map((k) => (
          <option key={k} value={k}>
            {t(k)}
          </option>
        ))}
      </select>
    </div>
  );
}
