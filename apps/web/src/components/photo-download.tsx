'use client';
import {useQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useId} from 'react';
import {api} from '@/lib/api';
import {errorKey} from '@/lib/errors';
import {jobActive} from '@/lib/scan';
import type {PhotoDownloadStatus} from '@/lib/photo-download';
import {useDiscText} from './disc-text';
import {Err} from './err';

type Props = {
  jobId: string;
  label: (photoId: string) => string;
  onDownload: (failedIds: string[]) => void; // the link was used
};

/** How far a download is, the link to it when the files are ready, and the photos that failed. */
export function PhotoDownload({jobId, label, onDownload}: Props) {
  const t = useTranslations();
  const {size} = useDiscText();
  const detailsId = useId();
  const download = useQuery({
    queryKey: ['download', jobId],
    queryFn: () => api<PhotoDownloadStatus>(`/downloads/${jobId}`),
    // a ready one is asked again now and then: the files go after 6 hours
    refetchInterval: (q) => (q.state.data && jobActive(q.state.data.status) ? 2000 : q.state.data?.ready ? 60_000 : false),
  });
  const d = download.data;
  const busy = d !== undefined && jobActive(d.status);
  const gone = d?.status === 'done' && !d.ready;

  return (
    <div>
      <h3>{t('export.download.title')}</h3>
      <Err error={download.error} />
      {busy && <progress aria-label={t('export.download.title')} value={d.status === 'queued' ? undefined : d.progress} max={1} />}
      <p role="status">
        {busy ? t('export.download.preparing') : d?.ready ? t('export.download.ready') : gone ? t('errors.download_gone') : ''}
      </p>
      {d?.ready && (
        <>
          <p>
            <a
              className="btn primary"
              href={`/api/downloads/${jobId}/file`}
              download
              aria-describedby={detailsId}
              onClick={() => onDownload(d.failed.map((f) => f.photo_id))}
            >
              {t('export.download.link')}
            </a>{' '}
            <span id={detailsId}>
              {d.name} · {t('export.download.files', {count: d.count})}, {size(d.size)}
            </span>
          </p>
          <p className="hint">{t('export.download.kept')}</p>
        </>
      )}
      {d?.status === 'failed' &&
        // `download_failed` also names a map or model download elsewhere: here it means every photo failed
        (d.error === 'download_failed' ? <p role="alert">{t('export.download.allFailed')}</p> : <Err error={d.error} />)}
      {d && d.failed.length > 0 && (
        <ul>
          {d.failed.map((f) => (
            <li key={f.photo_id}>
              {label(f.photo_id)}: {t('export.status.failed')} ({t(errorKey(f.error))})
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
