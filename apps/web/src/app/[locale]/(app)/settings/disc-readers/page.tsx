'use client';
import {useTranslations} from 'next-intl';
import {DiscReaders} from '@/components/disc-readers';
import {SettingsNav} from '@/components/settings-nav';

export default function Page() {
  const t = useTranslations('discReaders');
  return (
    <>
      <SettingsNav />
      <h1>{t('title')}</h1>
      <p>{t('intro')}</p>
      <DiscReaders />
    </>
  );
}
