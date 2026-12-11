'use client';
import {useTranslations} from 'next-intl';
import {Link, usePathname} from '@/i18n/navigation';

const pages = [
  ['/settings', 'settings.general'],
  ['/settings/scanners', 'scanners.title'],
  ['/settings/places', 'settings.places.title'],
  ['/settings/maps', 'settings.maps.title'],
  ['/settings/drivers', 'settings.drivers.title'],
  ['/settings/platform', 'platform.title'],
] as const;

/** Tabs between the settings pages. */
export function SettingsNav() {
  const t = useTranslations();
  const here = usePathname().replace(/\/$/, '');
  return (
    <nav className="subnav" aria-label={t('settings.title')}>
      {pages.map(([href, key]) => (
        <Link key={href} href={href} aria-current={here === href ? 'page' : undefined}>
          {t(key)}
        </Link>
      ))}
    </nav>
  );
}
