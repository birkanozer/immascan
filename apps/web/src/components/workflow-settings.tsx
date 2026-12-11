'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';

/** Settings: open Split when a scan is done (default on); how long a finished photo keeps its
 * earlier render versions (default 5 days). */
export function WorkflowSettings() {
  const t = useTranslations('workflow');
  const te = useTranslations();
  const qc = useQueryClient();
  const split = useQuery({queryKey: ['auto-split'], queryFn: () => api<{enabled: boolean}>('/settings/auto_split')});
  const saveSplit = useMutation({
    mutationFn: (enabled: boolean) => api<{enabled: boolean}>('/settings/auto_split', 'PUT', {enabled}),
    onSuccess: (v) => qc.setQueryData(['auto-split'], v),
  });
  const versions = useQuery({queryKey: ['render-versions'], queryFn: () => api<{days: number}>('/settings/render_versions')});
  const saveDays = useMutation({
    mutationFn: (days: number) => api<{days: number}>('/settings/render_versions', 'PUT', {days}),
    onSuccess: (v) => qc.setQueryData(['render-versions'], v),
  });
  const error = split.error ?? saveSplit.error ?? versions.error ?? saveDays.error;
  return (
    <section>
      <h2>{t('title')}</h2>
      {split.data && (
        <>
          <label className="check">
            <input type="checkbox" checked={split.data.enabled} disabled={saveSplit.isPending} onChange={(e) => saveSplit.mutate(e.target.checked)} />
            {t('autoSplit')}
          </label>
          <p>
            <small>{t('autoSplitHelp')}</small>
          </p>
        </>
      )}
      {versions.data && (
        <>
          <label>
            {t('versionDays')}
            <input
              type="number"
              min={0}
              max={365}
              defaultValue={versions.data.days}
              aria-describedby="version-days-help"
              onBlur={(e) => e.target.value && Number(e.target.value) !== versions.data.days && saveDays.mutate(Number(e.target.value))}
            />
          </label>
          <p id="version-days-help">
            <small>{t('versionDaysHelp')}</small>
          </p>
        </>
      )}
      {error && <p role="alert">{te(errorKey(errorCode(error)))}</p>}
    </section>
  );
}
