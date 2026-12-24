'use client';
import {useTranslations} from 'next-intl';
import {AutoColourSettings} from '@/components/auto-colour-settings';
import {AutoDustSettings} from '@/components/auto-dust-settings';
import {AutoTagSettings} from '@/components/auto-tag-settings';
import {CleanupSettings} from '@/components/cleanup-settings';
import {FaceDataSettings} from '@/components/face-data-settings';
import {ModelsSettings} from '@/components/models-settings';
import {OrientationDebugSettings} from '@/components/orientation-debug-settings';
import {OrientationSettings} from '@/components/orientation-settings';
import {SettingsNav} from '@/components/settings-nav';
import {StageSettings} from '@/components/stage-settings';
import {ThemeSettings} from '@/components/theme-settings';
import {VideoSettings} from '@/components/video-settings';
import {WorkflowSettings} from '@/components/workflow-settings';

export default function Page() {
  const t = useTranslations();
  return (
    <>
      <SettingsNav />
      <h1>{t('nav.settings')}</h1>
      <WorkflowSettings />
      <ThemeSettings />
      <AutoColourSettings />
      <AutoDustSettings />
      <OrientationSettings />
      <CleanupSettings />
      <StageSettings />
      <AutoTagSettings />
      <VideoSettings />
      <ModelsSettings />
      <OrientationDebugSettings />
      <FaceDataSettings />
    </>
  );
}
