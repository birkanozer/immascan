'use client';
import {QueryClient, QueryClientProvider} from '@tanstack/react-query';
import {PrimeReactProvider} from 'primereact/api';
import {useState} from 'react';

export function Providers({children}: {children: React.ReactNode}) {
  const [client] = useState(() => new QueryClient({defaultOptions: {queries: {retry: false}}}));
  return (
    <QueryClientProvider client={client}>
      <PrimeReactProvider>{children}</PrimeReactProvider>
    </QueryClientProvider>
  );
}
