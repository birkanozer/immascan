'use client';
import {keepPreviousData, useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useFormatter, useTranslations} from 'next-intl';
import {type ReactNode, useId, useState} from 'react';
import {useAlbumName} from '@/components/album-picker';
import {useConfirm} from '@/components/confirm';
import {useDiscText} from '@/components/disc-text';
import {Err} from '@/components/err';
import {Link} from '@/i18n/navigation';
import {useAlbums} from '@/lib/albums';
import {api} from '@/lib/api';
import {
  albumPreset,
  type Disc,
  discAlbum,
  type DiscImport,
  type DiscPhotoList,
  type DiscPhotos,
  discsWithJob,
  listState,
  photosState,
  skippedDiscs,
  useDiscPhotos,
} from '@/lib/discs';
import {useApi} from '@/lib/geo';
import {useJobList} from '@/lib/jobs';
import {jobActive} from '@/lib/scan';

/** What an import or a check changes on the disc pages. */
const TOUCHED = ['disc-photos', 'discs-photos', 'albums', 'jobs'];

/** A bar with its numbers; without a total yet it only shows that something moves. */
function Progress({label, done, total}: {label: string; done: number; total: number}) {
  const t = useTranslations('discs.photos');
  return (
    <>
      <progress aria-label={label} {...(total > 0 && {value: done, max: total})} />
      {total > 0 && <p>{t('progress', {done, total})}</p>}
    </>
  );
}

/** How the last import ended, each line only when there is something to say. */
function Result({disc, run}: {disc: Disc; run: DiscImport}) {
  const t = useTranslations('discs.photos');
  const text = useDiscText();
  // it goes on after the import, and for the videos of every disc in one job
  const looking = (useJobList().data?.items ?? []).some((j) => j.kind === 'video_scan' && jobActive(j.status));
  const review = (chunks: ReactNode, unsure = false) => (
    <Link href={{pathname: '/review', query: {disc: disc.id, ...(unsure && {unsure: '1'})}}}>{chunks}</Link>
  );
  return (
    <>
      {run.status === 'stopped' && <p>{t('stopped')}</p>}
      {run.status === 'failed' && <Err error={run.error ?? 'import_failed'} />}
      {run.added + run.videos_added > 0 && (
        <p>
          <strong>{t('added', text.things(run.added, run.videos_added))}</strong> {!run.accept && review(t('reviewThem'))}
        </p>
      )}
      {run.held > 0 && <p>{review(t('held', {count: run.held, kind: text.things(run.added, run.videos_added).kind}))}</p>}
      {run.videos_added + run.videos_completed > 0 && looking && <p>{t('looking')}</p>}
      {run.copies + run.videos_copies > 0 && <p>{t('copies', text.things(run.copies, run.videos_copies))}</p>}
      {run.completed + run.videos_completed > 0 && <p>{t('completed', text.things(run.completed, run.videos_completed))}</p>}
      {run.sideways > 0 && <p>{review(t('sideways', {count: run.sideways}), true)}</p>}
    </>
  );
}

/** Which photos and videos would come in, into which album, and the two ways to take them. */
function Offer({disc, photos}: {disc: Disc; photos: DiscPhotos}) {
  const t = useTranslations('discs.photos');
  const td = useTranslations('discs');
  const ta = useTranslations('albums');
  const text = useDiscText();
  const albumName = useAlbumName();
  const albums = useAlbums();
  const [picked, setPicked] = useState<string | null>(null);
  const [withDeleted, setWithDeleted] = useState(false);
  const [withVideos, setWithVideos] = useState(true);
  const [withRetry, setWithRetry] = useState(false);
  const own = discAlbum(disc);
  const preset = albumPreset(albums.data, own);
  const album = picked ?? preset;
  const {ready, unchecked, whole, partly, choice, videos, retry} = photosState(photos, {withDeleted, withVideos, withRetry});
  const clips = photos.videos;
  const fresh = videos ? clips.new : 0;
  const deleted = withDeleted && !videos ? 0 : clips.deleted;
  const reading = disc.state === 'reading' || disc.state === 'waiting' || disc.indexing;
  const start = useApi(
    (accept: boolean) => api(`/discs/${disc.id}/photos`, 'POST', {accept, with_deleted: withDeleted, videos, ...(videos && withRetry && {retry: true}), ...(album ? {album_id: album} : {new_album: own})}),
    ...TOUCHED,
  );
  const disabled = !ready || reading || start.isPending;
  return (
    <>
      {photos.new + fresh > 0 && (
        <p>
          <strong>{t('new', text.things(photos.new, fresh))}</strong>
        </p>
      )}
      {choice > 0 && (
        <label>
          <span>
            <input type="checkbox" checked={withVideos} onChange={(e) => setWithVideos(e.target.checked)} />{' '}
            {/* only the size of the new ones is known */}
            {choice > clips.new ? t('withVideos', {count: choice}) : t('withVideosSize', {count: choice, size: text.size(clips.new_bytes)})}
          </span>
        </label>
      )}
      {unchecked + (videos ? clips.unchecked : 0) > 0 && <p>{t('unchecked', text.things(unchecked, videos ? clips.unchecked : 0))}</p>}
      {photos.known + clips.known > 0 && <p>{t('known', text.things(photos.known, clips.known))}</p>}
      {photos.new + fresh > 0 && (
        <ul className="chips">
          {whole > 0 && <li className="chip">{td('wholeCount', {n: text.count(whole)})}</li>}
          {partly > 0 && <li className="chip">{td('partlyCount', {n: text.count(partly)})}</li>}
          {photos.new_carved > 0 && <li className="chip">{t('carved', {count: photos.new_carved})}</li>}
        </ul>
      )}
      {photos.deleted + clips.deleted > 0 && (
        <>
          {photos.deleted + deleted > 0 && <p>{t(withDeleted ? 'deletedToo' : 'deleted', text.things(photos.deleted, deleted))}</p>}
          <label>
            <span>
              <input type="checkbox" checked={withDeleted} onChange={(e) => setWithDeleted(e.target.checked)} /> {t('withDeleted')}
            </span>
          </label>
        </>
      )}
      {retry > 0 && videos && (
        <label>
          <span>
            <input type="checkbox" checked={withRetry} onChange={(e) => setWithRetry(e.target.checked)} /> {t('withRetry', {count: retry})}
          </span>
        </label>
      )}
      <label>
        {ta('album')}
        <select value={album} onChange={(e) => setPicked(e.target.value)}>
          {!preset && <option value="">{t('newAlbum', {name: own})}</option>}
          {albums.data?.map((a) => (
            <option key={a.id} value={a.id}>
              {albumName(a)}
            </option>
          ))}
        </select>
      </label>
      <div className="row">
        <button type="button" className="btn primary" disabled={disabled} onClick={() => start.mutate(true)}>
          {t('accept')}
        </button>
        <button type="button" className="btn" disabled={disabled} onClick={() => start.mutate(false)}>
          {t('review')}
        </button>
      </div>
      <Err error={start.error ?? albums.error} />
      <p className="hint">{t(reading ? 'readingHelp' : 'acceptHelp')}</p>
    </>
  );
}

/** The photos and videos of one disc: what is new, the import, how it ended. */
export function DiscPhotosSection({disc}: {disc: Disc}) {
  const t = useTranslations('discs.photos');
  const td = useTranslations('discs');
  const text = useDiscText();
  const {data, error} = useDiscPhotos(disc);
  const stop = useApi(() => api(`/discs/${disc.id}/photos/stop`, 'POST'), ...TOUCHED);
  // as the last import did it; without one no video can have failed in it
  const again = useApi(
    (run: DiscImport) => api(`/discs/${disc.id}/photos`, 'POST', {accept: run.accept, album_id: run.album_id, videos: true, retry: true}),
    ...TOUCHED,
  );
  const s = data && photosState(data);
  if (!error && (!s || s.empty)) return null;
  const run = data?.import;
  const missing = s && (
    <>
      {s.failed + s.failedVideos - s.retry > 0 && <p>{t('failed', text.things(s.failed, s.failedVideos - s.retry))}</p>}
      {s.retry > 0 && <p>{t('retry', {count: s.retry})}</p>}
      {/* next to something new it is a choice of the import */}
      {s.retry > 0 && run && !s.offer && (
        <div className="row">
          <button type="button" className="btn" disabled={again.isPending} onClick={() => again.mutate(run)}>
            {t('tryAgain')}
          </button>
        </div>
      )}
      <Err error={again.error} />
      {data.videos.unknown > 0 && <p>{t('unknown', {count: data.videos.unknown})}</p>}
      {data.videos.skipped > 0 && <p>{t('tooMany', {count: data.videos.skipped})}</p>}
      {data.lost + data.videos.lost > 0 && <p>{t('lost', text.things(data.lost, data.videos.lost))}</p>}
    </>
  );
  return (
    <section aria-labelledby="photos-h">
      <h2 id="photos-h">{t('title')}</h2>
      <Err error={error} />
      {s && (
        <>
          {(s.checking || s.importing) && (
            <p role="status" aria-busy="true">
              {s.copying?.step === 'copy' ? t('copying', {n: s.copying.n, total: s.copying.total}) : t(s.checking ? 'checking' : s.copying ? 'checkingVideos' : 'importing')}
            </p>
          )}
          {s.checking && <Progress label={t('checking')} done={data.checked} total={data.total} />}
          {s.copying?.step === 'copy' && <progress aria-label={t('copyingLabel')} value={s.copying.done} max={s.copying.total} />}
          {s.importing && !s.checking && !s.copying && <Progress label={t('importing')} done={s.done} total={data.import?.total ?? 0} />}
          {s.importing && (
            <>
              {s.checking && <p>{t('afterCheck')}</p>}
              <div className="row">
                <button type="button" className="btn" disabled={stop.isPending} onClick={() => stop.mutate(undefined)}>
                  {td('action.stop')}
                </button>
              </div>
            </>
          )}
          <Err error={stop.error} />
          {s.result && <Result disc={disc} run={s.result} />}
          {s.result && missing}
          {s.offer && <Offer disc={disc} photos={data} />}
          {s.nothing && <p>{t('nothing', text.things(data.known, data.videos.known))}</p>}
          {!s.result && !s.checking && !s.importing && missing}
          {s.finished && (
            <p>
              {t('finished', {size: text.size(disc.image_bytes), kind: text.things(data.total, data.videos.known + data.videos.deleted).kind})}
              {data.others > 0 && ` ${t('others', {count: data.others, discs: 1})}`}
            </p>
          )}
        </>
      )}
    </section>
  );
}

/** Above the list of discs: import what is new on any of them, delete the ones that are done. */
export function DiscsPhotos({discs}: {discs: Disc[]}) {
  const t = useTranslations('discs.photos');
  const text = useDiscText();
  const format = useFormatter();
  const confirm = useConfirm();
  const qc = useQueryClient();
  const headingId = useId();
  const jobs = useJobList().data?.items ?? [];
  const importing = discsWithJob(jobs, 'disc_import');
  const working = discsWithJob(jobs);
  const reading = discs.filter((d) => d.state === 'reading' || d.state === 'waiting').map((d) => d.id);
  // counting the photos and videos of every disc takes the server a second: not polled, only asked again when a disc job starts or ends
  const list = useQuery({
    queryKey: ['discs-photos', [...working].sort(), [...importing].sort()],
    queryFn: () => api<DiscPhotoList>('/discs/photos'),
    placeholderData: keepPreviousData,
    refetchOnWindowFocus: false,
    gcTime: 0,
  });
  const name = (id: string) => {
    const d = discs.find((x) => x.id === id);
    if (!d) return id;
    return d.label || !d.last_read_at ? text.name(d) : `${text.name(d)} (${text.date(d.last_read_at)})`;
  };
  const names = (ids: string[]) => format.list(ids.map(name));
  const start = useApi(
    () => api<{started: string[]; skipped: {id: string; code: string}[]}>('/discs/photos', 'POST', {accept: true}),
    ...TOUCHED,
  );
  const remove = useMutation({
    mutationFn: async (ids: string[]) => {
      for (const id of ids) await api(`/discs/${id}`, 'DELETE');
    },
    // also after an error: some may be gone
    onSettled: () => Promise.all(['discs', 'discs-photos'].map((k) => qc.invalidateQueries({queryKey: [k]}))),
  });
  // asked anew: the list may be old, and only the discs know how many files could not be opened
  const check = useMutation({
    mutationFn: async (ids: string[]) => {
      const done: string[] = [];
      let failed = 0;
      let failedVideos = 0;
      let others = 0;
      for (const id of ids) {
        const s = await api<DiscPhotos>(`/discs/${id}/photos`);
        if (!s.finished) continue;
        done.push(id);
        failed += photosState(s).failed;
        failedVideos += s.videos.failed;
        others += s.others;
      }
      return {done, failed, failedVideos, others};
    },
    onSuccess: ({done, failed, failedVideos, others}) => {
      if (!done.length) return qc.invalidateQueries({queryKey: ['discs-photos']});
      const question = [
        t('confirmDeleteThem', {count: done.length, names: names(done)}),
        others > 0 && t('others', {count: others, discs: done.length}),
        failed + failedVideos > 0 && t('confirmFailed', text.things(failed, failedVideos)),
      ];
      confirm.ask(question.filter(Boolean).join(' '), () => remove.mutate(done));
    },
  });
  const s = list.data && listState(list.data, importing);
  const skipped = skippedDiscs(start.data?.skipped, new Set([...working, ...reading]));
  const show = list.error || importing.size > 0 || skipped.busy.length > 0 || skipped.failed.length > 0 || remove.error || (s && (s.pending > 0 || s.finished.length > 0));
  return (
    <>
      {confirm.dialog}
      {show && (
        <section aria-labelledby={headingId}>
          <h2 id={headingId}>{t('title')}</h2>
          <Err error={list.error} />
          {importing.size > 0 && <p role="status">{t('running', {count: importing.size})}</p>}
          {list.data && s && s.pending > 0 && (
            <>
              <p>
                <strong>{t('pending', {discs: s.pending, ...text.things(list.data.new, list.data.new_videos)})}</strong>
              </p>
              {s.startable && (
                <>
                  <div className="row">
                    <button type="button" className="btn primary" disabled={start.isPending} onClick={() => start.mutate(undefined)}>
                      {t('accept')}
                    </button>
                  </div>
                  <p className="hint">
                    {t('acceptHelp')} {t('albumsHelp')}
                  </p>
                </>
              )}
            </>
          )}
          <Err error={start.error} />
          {skipped.busy.length > 0 && <p role="status">{t('busy', {count: skipped.busy.length, names: names(skipped.busy)})}</p>}
          {skipped.failed.map(({code, ids}) => (
            <div key={code}>
              <Err error={code} />
              <p>{t('skipped', {names: names(ids)})}</p>
            </div>
          ))}
          {s && s.finished.length > 0 && (
            <>
              <p>
                {t('finishedDiscs', {count: s.finished.length, size: text.size(s.bytes)})}
                {s.others > 0 && ` ${t('others', {count: s.others, discs: s.finished.length})}`}
              </p>
              <div className="row">
                <button type="button" className="btn danger" disabled={check.isPending || remove.isPending} onClick={() => check.mutate(s.finished)}>
                  {t('deleteThem', {count: s.finished.length})}
                </button>
              </div>
            </>
          )}
          <Err error={check.error ?? remove.error} />
        </section>
      )}
    </>
  );
}
