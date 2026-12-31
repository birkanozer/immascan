'use client';
import {useTranslations} from 'next-intl';
import {useId} from 'react';
import {EXPORT_FORMATS, type ExportFormat} from '@/lib/albums';

/** Output format of exported photos; `follow` names what "not chosen" (null) gives. */
export function FormatSelect({follow, value, onChange, hint}: {follow: string; value: ExportFormat | null; onChange: (f: ExportFormat | null) => void; hint?: string}) {
  const t = useTranslations('export');
  const id = useId();
  const hintId = `${id}-hint`;
  return (
    <div className="field">
      <label htmlFor={id}>{t('format')}</label>
      <select id={id} value={value ?? ''} aria-describedby={hint ? hintId : undefined} onChange={(e) => onChange((e.target.value || null) as ExportFormat | null)}>
        <option value="">{follow}</option>
        {EXPORT_FORMATS.map((f) => (
          <option key={f} value={f}>
            {t(`formats.${f}`)}
          </option>
        ))}
      </select>
      {hint && (
        <small id={hintId} className="hint">
          {hint}
        </small>
      )}
    </div>
  );
}
