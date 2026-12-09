'use client';
import {useRouter} from 'next/navigation';
import {useEffect} from 'react';
import {pickClientLocale} from '@/i18n/config';

export default function Home() {
  const router = useRouter();
  useEffect(() => router.replace(`/${pickClientLocale()}/scan/`), [router]);
  return null;
}
