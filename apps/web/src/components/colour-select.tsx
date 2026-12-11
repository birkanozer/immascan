'use client';
import {useTranslations} from 'next-intl';
import type {ColourChoice} from '@/lib/scan';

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
