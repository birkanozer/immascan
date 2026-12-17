import {hasLocale, NextIntlClientProvider} from 'next-intl';
import {setRequestLocale} from 'next-intl/server';
import {notFound} from 'next/navigation';
import {Providers} from '@/components/providers';
import {routing} from '@/i18n/routing';
import {brandMetadata} from '@/lib/brand';
import {applyTheme, THEME_KEY} from '@/lib/theme';
import 'primereact/resources/themes/lara-light-indigo/theme.css';
import 'primereact/resources/primereact.min.css';
import '../prime-dark.css';
import '../globals.css';

export const generateStaticParams = () => routing.locales.map((locale) => ({locale}));
export const dynamicParams = false;
export const metadata = brandMetadata;

// before first paint: body scripts run after the stylesheets above them have loaded
const themeScript = `(function(){try{var v=localStorage.getItem(${JSON.stringify(THEME_KEY)});(${applyTheme})(v==='light'||v==='dark'?v:'system')}catch(e){}})()`;

export default async function LocaleLayout({children, params}: {children: React.ReactNode; params: Promise<{locale: string}>}) {
  const {locale} = await params;
  if (!hasLocale(routing.locales, locale)) notFound();
  setRequestLocale(locale);
  return (
    <html lang={locale}>
      <body>
        <script dangerouslySetInnerHTML={{__html: themeScript}} />
        <NextIntlClientProvider>
          <Providers>{children}</Providers>
        </NextIntlClientProvider>
      </body>
    </html>
  );
}
