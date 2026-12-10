'use client';
import {useTranslations} from 'next-intl';
import {ImportPanel} from '@/components/import-panel';
import {RecentScans} from '@/components/recent-scans';
import {ScannerPanel} from '@/components/scanner-panel';

export default function Page() {
  const t = useTranslations();
  return (
    <>
      <h1>{t('nav.scan')}</h1>
      <p>{t('scan.tip')}</p>
      <ScannerPanel />
      <ImportPanel />
      <RecentScans />
    </>
  );
}
