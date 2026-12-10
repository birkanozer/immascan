'use client';
import {useTranslations} from 'next-intl';
import {AutoColourSettings} from '@/components/auto-colour-settings';
import {CleanupSettings} from '@/components/cleanup-settings';
import {FaceDataSettings} from '@/components/face-data-settings';
import {ModelsSettings} from '@/components/models-settings';
import {StageSettings} from '@/components/stage-settings';
import {Link} from '@/i18n/navigation';

const pages = ['places', 'maps'] as const;

export default function Page() {
  const t = useTranslations();
  return (
    <>
      <h1>{t('nav.settings')}</h1>
      <ul>
        {pages.map((p) => (
          <li key={p}>
            <Link href={`/settings/${p}`}>{t(`settings.${p}.title`)}</Link>
          </li>
        ))}
        <li>
          <Link href="/settings/platform">{t('platform.title')}</Link>
        </li>
      </ul>
      <AutoColourSettings />
      <CleanupSettings />
      <StageSettings />
      <ModelsSettings />
      <FaceDataSettings />
    </>
  );
}
