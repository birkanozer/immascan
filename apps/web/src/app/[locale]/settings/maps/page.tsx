'use client';
import {useTranslations} from 'next-intl';
import {useEffect} from 'react';
import {Link, useRouter} from '@/i18n/navigation';

/** Old bookmark redirect: static export has no server redirects. Kept outside (app) so the fallback link renders without JS. */
export default function Page() {
  const t = useTranslations('settings');
  const router = useRouter();
  useEffect(() => {
    router.replace('/settings/places#maps');
  }, [router]);
  return (
    <main>
      <p>
        {t.rich('movedTo', {
          target: t('places.title'),
          link: (chunks) => <Link href="/settings/places#maps">{chunks}</Link>,
        })}
      </p>
    </main>
  );
}
