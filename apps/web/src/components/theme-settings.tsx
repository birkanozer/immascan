'use client';
import {useTranslations} from 'next-intl';
import {useId, useState} from 'react';
import {applyTheme, readTheme, type Theme, THEME_KEY, THEMES} from '@/lib/theme';

/** Light, dark or the device's scheme; kept in this browser only. */
export function ThemeSettings() {
  const t = useTranslations('theme');
  const id = useId();
  const [theme, setTheme] = useState<Theme>(readTheme);
  return (
    <section>
      <h2>{t('title')}</h2>
      <div className="field">
        <label htmlFor={id}>{t('label')}</label>
        <select
          id={id}
          value={theme}
          onChange={(e) => {
            const next = e.target.value as Theme;
            setTheme(next);
            try {
              localStorage.setItem(THEME_KEY, next);
            } catch {
              // storage blocked: the choice lasts for this page only
            }
            applyTheme(next);
          }}
        >
          {THEMES.map((v) => (
            <option key={v} value={v}>
              {t(v)}
            </option>
          ))}
        </select>
      </div>
    </section>
  );
}
