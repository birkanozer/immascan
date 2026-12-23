'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useId} from 'react';
import {Err} from '@/components/err';
import {api} from '@/lib/api';
import {Help} from '@/components/help';

/** Settings: open Split when a scan is done (default on); read printed dates off print borders
 * (default on, off in low-memory mode); how long a finished photo keeps its earlier render
 * versions (default 5 days). */
export function WorkflowSettings() {
  const t = useTranslations('workflow');
  const qc = useQueryClient();
  const id = useId();
  const splitHelp = `${id}-split-help`;
  const ocrHelp = `${id}-ocr-help`;
  const daysId = `${id}-days`;
  const daysHelp = `${id}-days-help`;
  const split = useQuery({queryKey: ['auto-split'], queryFn: () => api<{enabled: boolean}>('/settings/auto_split')});
  const saveSplit = useMutation({
    mutationFn: (enabled: boolean) => api<{enabled: boolean}>('/settings/auto_split', 'PUT', {enabled}),
    onSuccess: (v) => qc.setQueryData(['auto-split'], v),
  });
  const ocr = useQuery({queryKey: ['ocr-enabled'], queryFn: () => api<{enabled: boolean}>('/settings/ocr')});
  const saveOcr = useMutation({
    mutationFn: (enabled: boolean) => api<{enabled: boolean}>('/settings/ocr', 'PUT', {enabled}),
    onSuccess: (v) => qc.setQueryData(['ocr-enabled'], v),
  });
  const versions = useQuery({queryKey: ['render-versions'], queryFn: () => api<{days: number}>('/settings/render_versions')});
  const saveDays = useMutation({
    mutationFn: (days: number) => api<{days: number}>('/settings/render_versions', 'PUT', {days}),
    onSuccess: (v) => qc.setQueryData(['render-versions'], v),
  });
  const error = split.error ?? saveSplit.error ?? ocr.error ?? saveOcr.error ?? versions.error ?? saveDays.error;
  return (
    <section>
      <h2>{t('title')}</h2>
      {split.data && (
        <div className="field">
          <div className="label-row">
            <label className="check">
              <input
                type="checkbox"
                checked={split.data.enabled}
                disabled={saveSplit.isPending}
                aria-describedby={splitHelp}
                onChange={(e) => saveSplit.mutate(e.target.checked)}
              />
              {t('autoSplit')}
            </label>
            <Help id={splitHelp} text={t('autoSplitHelp')} />
          </div>
        </div>
      )}
      {ocr.data && (
        <div className="field">
          <div className="label-row">
            <label className="check">
              <input
                type="checkbox"
                checked={ocr.data.enabled}
                disabled={saveOcr.isPending}
                aria-describedby={ocrHelp}
                onChange={(e) => saveOcr.mutate(e.target.checked)}
              />
              {t('ocr')}
            </label>
            <Help id={ocrHelp} text={t('ocrHelp')} />
          </div>
        </div>
      )}
      {versions.data && (
        <div className="field">
          <div className="label-row">
            <label htmlFor={daysId}>{t('versionDays')}</label>
            <Help id={daysHelp} text={t('versionDaysHelp')} />
          </div>
          <input
            id={daysId}
            type="number"
            min={0}
            max={365}
            defaultValue={versions.data.days}
            aria-describedby={daysHelp}
            onBlur={(e) => e.target.value && Number(e.target.value) !== versions.data.days && saveDays.mutate(Number(e.target.value))}
          />
        </div>
      )}
      <Err error={error} />
    </section>
  );
}
