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
      {/* eslint-disable-next-line @next/next/no-img-element -- static export; one of the two shows (globals.css), so the logo follows a forced theme */}
      <img className="logo-light" src="/lockup-on-light.svg" alt={t('app.name')} height={48} />
      {/* eslint-disable-next-line @next/next/no-img-element -- static export */}
      <img className="logo-dark" src="/lockup-on-dark.svg" alt={t('app.name')} height={48} />
      {children}
    </main>
  );
}
