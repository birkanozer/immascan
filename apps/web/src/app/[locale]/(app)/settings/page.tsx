'use client';
import {useTranslations} from 'next-intl';

export default function Page() {
  return <p>{useTranslations('placeholder')('settings')}</p>;
}
