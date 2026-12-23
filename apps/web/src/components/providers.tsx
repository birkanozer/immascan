'use client';
import {QueryClient, QueryClientProvider} from '@tanstack/react-query';
import {IntlProvider, useLocale} from 'next-intl';
import {PrimeReactProvider} from 'primereact/api';
import {useEffect, useState} from 'react';
import {retryBusy} from '@/lib/errors';
import {applyTheme, readTheme} from '@/lib/theme';

export function Providers({children}: {children: React.ReactNode}) {
  const [client] = useState(() => new QueryClient({defaultOptions: {queries: {retry: retryBusy, retryDelay: 1000}}}));
  useEffect(() => applyTheme(readTheme()), []); // again after hydration, in case a stylesheet came late
  // times in the reader's zone: without this the static export keeps the zone of the machine that built it
  return (
    <IntlProvider locale={useLocale()} timeZone={Intl.DateTimeFormat().resolvedOptions().timeZone}>
      <QueryClientProvider client={client}>
        <PrimeReactProvider>{children}</PrimeReactProvider>
      </QueryClientProvider>
    </IntlProvider>
  );
}
