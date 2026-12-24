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
  const review = (chunks: ReactNode, unsure = false) => (
    <Link href={{pathname: '/review', query: {disc: disc.id, ...(unsure && {unsure: '1'})}}}>{chunks}</Link>
  );
  return (
    <>
      {run.status === 'stopped' && <p>{t('stopped')}</p>}
      {run.status === 'failed' && <Err error={run.error ?? 'import_failed'} />}
      {run.added > 0 && (
        <p>
          <strong>{t('added', {count: run.added})}</strong> {!run.accept && review(t('reviewThem'))}
        </p>
      )}
      {run.copies > 0 && <p>{t('copies', {count: run.copies})}</p>}
      {run.completed > 0 && <p>{t('completed', {count: run.completed})}</p>}
      {run.held > 0 && <p>{review(t('held', {count: run.held}))}</p>}
      {run.sideways > 0 && <p>{review(t('sideways', {count: run.sideways}), true)}</p>}
    </>
  );
}

/** Which photos would come in, into which album, and the two ways to take them. */
function Offer({disc, photos}: {disc: Disc; photos: DiscPhotos}) {
  const t = useTranslations('discs.photos');
  const td = useTranslations('discs');
  const ta = useTranslations('albums');
  const text = useDiscText();
  const albumName = useAlbumName();
  const albums = useAlbums();
  const [picked, setPicked] = useState<string | null>(null);
  const [withDeleted, setWithDeleted] = useState(false);
  const own = discAlbum(disc);
  const preset = albumPreset(albums.data, own);
  const album = picked ?? preset;
  const {ready, unchecked, whole} = photosState(photos, withDeleted);
  const reading = disc.state === 'reading' || disc.state === 'waiting' || disc.indexing;
  const start = useApi(
    (accept: boolean) => api(`/discs/${disc.id}/photos`, 'POST', {accept, with_deleted: withDeleted, ...(album ? {album_id: album} : {new_album: own})}),
    ...TOUCHED,
  );
  const disabled = !ready || reading || start.isPending;
  return (
    <>
      {photos.new > 0 && (
        <p>
          <strong>{t('new', {count: photos.new})}</strong>
        </p>
      )}
      {unchecked > 0 && <p>{t('unchecked', {count: unchecked})}</p>}
      {photos.known > 0 && <p>{t('known', {count: photos.known})}</p>}
      {photos.new > 0 && (
        <ul className="chips">
          {whole > 0 && <li className="chip">{td('wholeCount', {n: text.count(whole)})}</li>}
          {photos.new_partly > 0 && <li className="chip">{td('partlyCount', {n: text.count(photos.new_partly)})}</li>}
          {photos.new_carved > 0 && <li className="chip">{t('carved', {count: photos.new_carved})}</li>}
        </ul>
      )}
      {photos.deleted > 0 && (
        <>
          <p>{t(withDeleted ? 'deletedToo' : 'deleted', {count: photos.deleted})}</p>
          <label>
            <span>
              <input type="checkbox" checked={withDeleted} onChange={(e) => setWithDeleted(e.target.checked)} /> {t('withDeleted')}
            </span>
          </label>
        </>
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

/** The photos of one disc: what is new, the import, how it ended. */
export function DiscPhotosSection({disc}: {disc: Disc}) {
  const t = useTranslations('discs.photos');
  const td = useTranslations('discs');
  const text = useDiscText();
  const {data, error} = useDiscPhotos(disc);
  const stop = useApi(() => api(`/discs/${disc.id}/photos/stop`, 'POST'), ...TOUCHED);
  const s = data && photosState(data);
  if (!s && !error) return null;
  const missing = s && (
    <>
      {s.failed > 0 && <p>{t('failed', {count: s.failed})}</p>}
      {data.lost > 0 && <p>{t('lost', {count: data.lost})}</p>}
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
              {t(s.checking ? 'checking' : 'importing')}
            </p>
          )}
          {s.checking && <Progress label={t('checking')} done={data.checked} total={data.total} />}
          {s.importing && !s.checking && <Progress label={t('importing')} done={s.done} total={data.import?.total ?? 0} />}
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
          {s.nothing && <p>{t('nothing', {count: data.known})}</p>}
          {!s.result && !s.checking && !s.importing && missing}
          {s.finished && <p>{t('finished', {size: text.size(disc.image_bytes)})}</p>}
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
  // counting the photos of every disc takes the server a second: not polled, only asked again when a disc job starts or ends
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
  // asked anew: the list may be old, and only the discs know how many photos could not be opened
  const check = useMutation({
    mutationFn: async (ids: string[]) => {
      const done: string[] = [];
      let failed = 0;
      for (const id of ids) {
        const s = await api<DiscPhotos>(`/discs/${id}/photos`);
        if (!s.finished) continue;
        done.push(id);
        failed += photosState(s).failed;
      }
      return {done, failed};
    },
    onSuccess: ({done, failed}) => {
      if (!done.length) return qc.invalidateQueries({queryKey: ['discs-photos']});
      const question = [t('confirmDeleteThem', {count: done.length, names: names(done)}), failed > 0 && t('confirmFailed', {count: failed})];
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
                <strong>{t('pending', {discs: s.pending, photos: list.data.new})}</strong>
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
              <p>{t('finishedDiscs', {count: s.finished.length, size: text.size(s.bytes)})}</p>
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
