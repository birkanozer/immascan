'use client';
import {useTranslations} from 'next-intl';
import {CleanupSettings} from '@/components/cleanup-settings';
import {Link} from '@/i18n/navigation';

export default function Page() {
  const t = useTranslations();
  return (
    <>
      <h1>{t('nav.settings')}</h1>
      <ul>
        <li>
          <Link href="/settings/platform">{t('platform.title')}</Link>
        </li>
      </ul>
      <CleanupSettings />
    </>
  );
}
