'use client';
import {QueryClient, QueryClientProvider} from '@tanstack/react-query';
import {PrimeReactProvider} from 'primereact/api';
import {useEffect, useState} from 'react';
import {applyTheme, readTheme} from '@/lib/theme';

export function Providers({children}: {children: React.ReactNode}) {
  const [client] = useState(() => new QueryClient({defaultOptions: {queries: {retry: false}}}));
  useEffect(() => applyTheme(readTheme()), []); // again after hydration, in case a stylesheet came late
  return (
    <QueryClientProvider client={client}>
      <PrimeReactProvider>{children}</PrimeReactProvider>
    </QueryClientProvider>
  );
}
