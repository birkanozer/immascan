'use client';
import {useRouter} from 'next/navigation';
import {useEffect} from 'react';

/** Client-side redirect: static export has no server redirects or middleware. */
export function Redirect({to}: {to: string}) {
  const router = useRouter();
  useEffect(() => router.replace(to), [router, to]);
  return null;
}
