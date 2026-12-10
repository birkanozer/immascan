'use client';
import {useLocale, useTranslations} from 'next-intl';
import {locales, STORAGE_KEY} from '@/i18n/config';
import {usePathname, useRouter} from '@/i18n/navigation';

export function LocaleSwitch() {
  const t = useTranslations('header');
  const current = useLocale();
  const router = useRouter();
  const pathname = usePathname();
  return (
    <div className="locale-switch" role="group" aria-label={t('language')}>
      {locales.map((l) => (
        <button
          key={l}
          type="button"
          className="btn"
          lang={l}
          aria-pressed={l === current}
          onClick={() => {
            localStorage.setItem(STORAGE_KEY, l);
            router.replace(pathname, {locale: l});
          }}
        >
          {l.toUpperCase()}
        </button>
      ))}
    </div>
  );
}
