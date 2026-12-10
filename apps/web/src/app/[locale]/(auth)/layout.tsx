'use client';
import {useTranslations} from 'next-intl';
import {useEffect} from 'react';
import {LocaleSwitch} from '@/components/locale-switch';
import {usePathname, useRouter} from '@/i18n/navigation';
import {useSetup} from '@/lib/auth';

export default function AuthLayout({children}: {children: React.ReactNode}) {
  const t = useTranslations();
  const router = useRouter();
  const pathname = usePathname();
  const passwordSet = useSetup().data?.password_set;
  useEffect(() => {
    if (passwordSet === false && !pathname.startsWith('/setup')) router.replace('/setup');
    if (passwordSet === true && pathname.startsWith('/setup')) router.replace('/login');
  }, [passwordSet, pathname, router]);
  return (
    <main className="auth">
      <LocaleSwitch />
      <picture>
        <source srcSet="/lockup-on-dark.svg" media="(prefers-color-scheme: dark)" />
        <img src="/lockup-on-light.svg" alt={t('app.name')} height={48} />
      </picture>
      {children}
    </main>
  );
}
