'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useId} from 'react';
import {useConfirm} from '@/components/confirm';
import {Err} from '@/components/err';
import {api} from '@/lib/api';
import {debugLogs, type DebugState, type OcrDebugState} from '@/lib/orientation';
import {Help} from '@/components/help';

const KEY = ['orientation-debug'];
const BASE = '/settings/orientation/debug';
const OCR_KEY = ['ocr-debug'];
const OCR = '/settings/ocr/debug';

/** Settings > Debug: log the cut's orientation guesses (no pictures) and whether the user kept
 * them, to compare the models on real scans, and the border-text reads with what came of their
 * date hints; download either log or clear both. */
export function OrientationDebugSettings() {
  const t = useTranslations('debug');
  const confirm = useConfirm();
  const qc = useQueryClient();
  const helpId = useId();
  const state = useQuery({queryKey: KEY, queryFn: () => api<DebugState>(BASE)});
  const ocr = useQuery({queryKey: OCR_KEY, queryFn: () => api<OcrDebugState>(OCR)});
  const save = useMutation({
    mutationFn: (enabled: boolean) => api<DebugState>(BASE, 'PUT', {enabled}),
    onSuccess: (s) => qc.setQueryData(KEY, s),
  });
  const clear = useMutation({
    mutationFn: () => api(`${BASE}/log`, 'DELETE'), // clears the border-text log too
    onSuccess: () => Promise.all([qc.invalidateQueries({queryKey: KEY}), qc.invalidateQueries({queryKey: OCR_KEY})]),
  });
  const s = state.data;
  const o = ocr.data;
  const error = state.error ?? ocr.error ?? save.error ?? clear.error;
  if (!s)
    return error ? (
      <section>
        <h2>{t('title')}</h2>
        <Err error={error} />
      </section>
    ) : null;
  const logs = debugLogs(s.rows, o?.rows);
  return (
    <section>
      {confirm.dialog}
      <h2>{t('title')}</h2>
      <div className="field">
        <div className="label-row">
          <label className="check">
            <input type="checkbox" checked={s.enabled} disabled={save.isPending} aria-describedby={helpId} onChange={(e) => save.mutate(e.target.checked)} />
            {t('label')}
          </label>
          <Help id={helpId} text={t('help')} />
        </div>
      </div>
      <div role="status">
        {logs.orientation && <p>{t('counts', {rows: s.rows, accepted: s.accepted, corrected: s.corrected, pending: s.pending, deleted: s.deleted})}</p>}
        {o && logs.ocr && (
          <p>{t('ocrCounts', {rows: o.rows, applied: o.applied, corrected: o.corrected, dismissed: o.dismissed, ignored: o.ignored, pending: o.pending, noText: o.no_text, failed: o.failed, deleted: o.deleted})}</p>
        )}
        {!logs.any && <p>{t(clear.isSuccess ? 'cleared' : 'empty')}</p>}
      </div>
      {logs.any && (
        <div className="row">
          {/* plain links: the session cookie goes with them and the browser saves the file */}
          {logs.orientation &&
            (['csv', 'json'] as const).map((ext) => (
              <a key={ext} className="btn" href={`/api${BASE}/log.${ext}`} download>
                {t(ext)}
              </a>
            ))}
          {logs.ocr &&
            (['csv', 'json'] as const).map((ext) => (
              <a key={`ocr-${ext}`} className="btn" href={`/api${OCR}/log.${ext}`} download>
                {t(ext === 'csv' ? 'ocrCsv' : 'ocrJson')}
              </a>
            ))}
          <button type="button" className="btn danger" disabled={clear.isPending} onClick={() => confirm.ask(t('confirm'), () => clear.mutate())}>
            {t('clear')}
          </button>
        </div>
      )}
      <Err error={error} />
    </section>
  );
}
