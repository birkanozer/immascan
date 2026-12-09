export const locales = ['en', 'tr'] as const;
export type Locale = (typeof locales)[number];
export const defaultLocale: Locale = 'en';
export const STORAGE_KEY = 'immascan.locale';

export const isLocale = (v: unknown): v is Locale => locales.includes(v as Locale);

/** saved choice, else first supported browser language, else English. */
export function pickLocale(saved: string | null | undefined, browser: readonly string[]): Locale {
  if (isLocale(saved)) return saved;
  for (const tag of browser) {
    const base = tag.toLowerCase().split('-')[0];
    if (isLocale(base)) return base;
  }
  return defaultLocale;
}

export const pickClientLocale = (): Locale =>
  pickLocale(localStorage.getItem(STORAGE_KEY), navigator.languages);
