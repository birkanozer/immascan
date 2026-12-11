'use client';
import {useQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useEffect, useState} from 'react';
import {AlbumPicker} from '@/components/album-picker';
import {ImportPanel} from '@/components/import-panel';
import {JobLine} from '@/components/job-line';
import {RecentScans} from '@/components/recent-scans';
import {ScannerPanel} from '@/components/scanner-panel';
import {useRouter} from '@/i18n/navigation';
import {autoSplit, DEFAULT, DEFAULT_ALBUM, useAlbums} from '@/lib/albums';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {useJobList} from '@/lib/jobs';
import {type Job, jobActive} from '@/lib/scan';

/** Scans and imports that were already running when the page opened (you left and came back):
 * their progress shows again, and a finished one refreshes the list below. */
function Resumed({onScanned}: {onScanned: (job: Job) => void}) {
  const t = useTranslations();
  const list = useJobList();
  const [resumed, setResumed] = useState<{id: string; scan: boolean}[] | null>(null);
  useEffect(() => {
    if (resumed !== null || !list.data) return;
    const active = list.data.items.filter((j) => (j.kind === 'scan' || j.kind === 'import') && jobActive(j.status));
    // eslint-disable-next-line react-hooks/set-state-in-effect -- one-shot snapshot of what was running on arrival
    setResumed(active.map((j) => ({id: j.id, scan: j.kind === 'scan'})));
  }, [list.data, resumed]);
  return (
    <ul className="jobs">
      {(resumed ?? []).map((j) => (
        <JobLine key={j.id} id={j.id} label={t(j.scan ? 'scan.job' : 'import.title')} onDone={j.scan ? onScanned : undefined} />
      ))}
    </ul>
  );
}

export default function Page() {
  const t = useTranslations();
  const router = useRouter();
  const setting = useQuery({queryKey: ['auto-split'], queryFn: () => api<{enabled: boolean}>('/settings/auto_split')});
  const albums = useAlbums();
  const [albumId, setAlbum] = useState(DEFAULT_ALBUM); // none picked: the Default album
  const list = albums.data ?? [];
  const album = list.find((a) => a.id === albumId) ?? DEFAULT;
  // a scan seen finishing while this page is open goes on to Split (its album's preset, else the
  // setting, default on); one that finishes after you left keeps you where you are
  const onScanned = (job: Job) => {
    const scan = job.payload?.scan_id;
    const own = list.find((a) => a.id === (job.payload?.album_id ?? DEFAULT_ALBUM));
    if (autoSplit(own?.presets.auto_split, setting.data?.enabled) && typeof scan === 'string') router.push({pathname: '/split', query: {scan}});
  };
  return (
    <>
      <h1>{t('nav.scan')}</h1>
      <p>{t('scan.tip')}</p>
      <p>
        <small>{t('scan.colourHelp')}</small>
      </p>
      {albums.isError && <p role="alert">{t(errorKey(errorCode(albums.error)))}</p>}
      <AlbumPicker albums={list.length ? list : [DEFAULT]} value={album.id} onChange={setAlbum} />
      <Resumed onScanned={onScanned} />
      <div className="cols">
        <ScannerPanel album={album} onScanned={onScanned} />
        <ImportPanel album={album} />
      </div>
      <RecentScans />
    </>
  );
}
