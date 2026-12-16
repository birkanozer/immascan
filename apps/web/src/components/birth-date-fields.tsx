'use client';
import {useLocale, useTranslations} from 'next-intl';
import {useId} from 'react';
import {type BirthForm, type Precision, monthNames} from '@/lib/birth-date';

/** Birth date inputs: a precision choice, then year, month and day as far as it goes. Labels sit in a `.row` form. */
export function BirthDateFields({value, onChange}: {value: BirthForm; onChange: (v: BirthForm) => void}) {
  const t = useTranslations('birthDate');
  const locale = useLocale();
  const helpId = useId();
  const set = (patch: Partial<BirthForm>) => onChange({...value, ...patch});
  return (
    <>
      <label>
        {t('precision')}
        <select value={value.precision} aria-describedby={helpId} onChange={(e) => set({precision: e.target.value as Precision})}>
          <option value="year">{t('year')}</option>
          <option value="month">{t('month')}</option>
          <option value="day">{t('day')}</option>
        </select>
      </label>
      <label>
        {t('yearField')}
        <input type="number" min={1800} max={2200} value={value.year} aria-describedby={helpId} onChange={(e) => set({year: e.target.value})} />
      </label>
      {value.precision !== 'year' && (
        <label>
          {t('monthField')}
          <select value={value.month} aria-describedby={helpId} onChange={(e) => set({month: e.target.value})}>
            <option value="" />
            {monthNames(locale).map((name, i) => (
              <option key={name} value={i + 1}>
                {name}
              </option>
            ))}
          </select>
        </label>
      )}
      {value.precision === 'day' && (
        <label>
          {t('dayField')}
          <input type="number" min={1} max={31} value={value.day} aria-describedby={helpId} onChange={(e) => set({day: e.target.value})} />
        </label>
      )}
      <small className="hint" id={helpId}>
        {t('help')}
      </small>
    </>
  );
}
