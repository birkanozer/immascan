'use client';
import {useTranslations} from 'next-intl';
import {CleanupSettings} from '@/components/cleanup-settings';
import {ExportSend} from '@/components/export-send';
import {ExportTargets} from '@/components/export-targets';

export default function Page() {
  return (
    <>
      <h1>{useTranslations('export')('title')}</h1>
      <div className="cols">
        <ExportTargets />
        <ExportSend />
      </div>
      <CleanupSettings />
    </>
  );
}
