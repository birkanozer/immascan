'use client';
import {useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useEffect, useState} from 'react';
import {HeaderJobs} from '@/components/header-jobs';
import {LocaleSwitch} from '@/components/locale-switch';
import {Link, usePathname, useRouter} from '@/i18n/navigation';
import {api, ApiError} from '@/lib/api';
import {useSession, useSetup} from '@/lib/auth';
import {errorCode, errorKey, loggedOut} from '@/lib/errors';

const sections = ['scan', 'review', 'gallery', 'albums', 'people', 'export', 'jobs', 'settings'] as const;

export default function AppLayout({children}: {children: React.ReactNode}) {
  const t = useTranslations();
  const router = useRouter();
  const pathname = usePathname();
  const qc = useQueryClient();
  const setup = useSetup();
  const passwordSet = setup.data?.password_set;
  const session = useSession(passwordSet === true);
  const [logoutError, setLogoutError] = useState<string | null>(null);
  const wide = ['/review', '/split'].some((p) => pathname.startsWith(p)); // photo work screens use the full width; Gallery and the rest share the page column
  const unauthorized = session.error instanceof ApiError && session.error.status === 401;

  useEffect(() => {
    if (passwordSet === false) router.replace('/setup');
    else if (unauthorized) router.replace('/login');
  }, [passwordSet, unauthorized, router]);

  // a 401 means "go to /login" (the effect above); any other failure must not spin forever
  const failure = setup.isError ? setup : session.isError && !unauthorized ? session : null;
  if (failure)
    return (
      <main>
        <p role="alert">{t(errorKey(errorCode(failure.error)))}</p>
        <button type="button" className="btn" onClick={() => failure.refetch()}>
          {t('app.retry')}
        </button>
      </main>
    );
  if (!session.isSuccess) return <main aria-busy="true">{t('app.loading')}</main>;

  return (
    <>
      <header>
        {/* eslint-disable-next-line @next/next/no-img-element -- static export; one of the two shows (globals.css), so the logo follows a forced theme */}
        <img className="logo-light" src="/lockup-on-light.svg" alt={t('app.name')} height={32} />
        {/* eslint-disable-next-line @next/next/no-img-element -- static export */}
        <img className="logo-dark" src="/lockup-on-dark.svg" alt={t('app.name')} height={32} />
        <nav aria-label={t('nav.label')}>
          {sections.map((s) => (
            <Link key={s} href={`/${s}`} aria-current={pathname.startsWith(`/${s}`) ? 'page' : undefined}>
              {t(`nav.${s}`)}
            </Link>
          ))}
        </nav>
        <HeaderJobs />
        <LocaleSwitch />
        <button
          type="button"
          className="btn"
          onClick={async () => {
            try {
              await api('/logout', 'POST');
            } catch (err) {
              if (!loggedOut(err)) return setLogoutError(errorCode(err)); // still logged in: stay put
            }
            qc.clear();
            router.replace('/login');
          }}
        >
          {t('header.logout')}
        </button>
      </header>
      {logoutError && <p role="alert">{t(errorKey(logoutError))}</p>}
      <main className={wide ? 'wide' : undefined}>{children}</main>
    </>
  );
}
