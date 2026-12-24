'use client';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useSearchParams} from 'next/navigation';
import {useLocale, useTranslations} from 'next-intl';
import {Dialog} from 'primereact/dialog';
import {Suspense, useState} from 'react';
import {AlbumMove} from '@/components/album-move';
import {useAlbumName} from '@/components/album-picker';
import {Err} from '@/components/err';
import {PhotoDelete} from '@/components/photo-delete';
import {VideoBadge, VideoPlayer} from '@/components/video-stage';
import {useRouter} from '@/i18n/navigation';
import {useAlbums} from '@/lib/albums';
import {api, apiAll} from '@/lib/api';
import {errorCode} from '@/lib/errors';
import {type Video, withLength} from '@/lib/video';

type Finished = {id: string; status: 'ready' | 'exported'; album_id: string; rotation: number; updated_at: string; video: Video | null};

export default function Page() {
  return (
    <Suspense>
      <Gallery />
    </Suspense>
  );
}

const STEP = 200; // photos shown at once: each has its own controls, and thousands freeze the page

/** Finished photos (ready and exported) as saved: the current render only. */
function Gallery() {
  const t = useTranslations('gallery');
  const te = useTranslations();
  const locale = useLocale();
  const router = useRouter();
  const qc = useQueryClient();
  const name = useAlbumName();
  const albums = useAlbums();
  const [album, setAlbum] = useState(useSearchParams().get('album') ?? '');
  const [shown, setShown] = useState(STEP);
  const [open, setOpen] = useState<Finished | null>(null);
  const [error, setError] = useState<string | null>(null);
  const photos = useQuery({
    queryKey: ['photos', 'finished', album],
    queryFn: () => apiAll<Finished>(`/photos?status=ready&status=exported${album ? `&album=${encodeURIComponent(album)}` : ''}`),
  });
  const src = (p: Finished) => `/api/photos/${p.id}/image?variant=preview&r=${p.rotation}&v=${p.updated_at}`;
  const albumOf = (p: Finished) => name(albums.data?.find((a) => a.id === p.album_id));

  /** Back to Review (status review; date, place, names and settings stay), on this photo. */
  async function edit(p: Finished) {
    setError(null);
    try {
      await api(`/photos/${p.id}`, 'PATCH', {status: 'review'});
      await qc.invalidateQueries({queryKey: ['photos']});
      router.push({pathname: '/review', query: {photo: p.id}});
    } catch (err) {
      setError(errorCode(err));
    }
  }

  const items = photos.data?.items ?? [];
  return (
    <section>
      <h1>{t('title')}</h1>
      <p>{t('intro')}</p>
      <label className="inline">
        {t('album')}
        <select
          value={album}
          onChange={(e) => {
            setAlbum(e.target.value);
            setShown(STEP);
          }}
        >
          <option value="">{t('all')}</option>
          {albums.data?.map((a) => (
            <option key={a.id} value={a.id}>
              {name(a)}
            </option>
          ))}
        </select>
      </label>
      <Err error={error ?? photos.error} />
      {photos.isPending ? (
        <p aria-busy="true">{te('app.loading')}</p>
      ) : items.length === 0 ? (
        <p>{t('empty')}</p>
      ) : (
        <ul className="gallery">
          {items.slice(0, shown).map((p, n) => (
            <li key={p.id}>
              <button type="button" className="thumb" onClick={() => setOpen(p)} aria-label={p.video ? withLength(t('openVideo', {n: n + 1}), p.video, locale) : t('open', {n: n + 1})}>
                {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
                <img src={src(p)} alt="" loading="lazy" />
                {p.video && <VideoBadge video={p.video} />}
              </button>
              <small>
                {albumOf(p)} · {t(p.status)}
              </small>
              <button type="button" className="btn" disabled={p.status === 'exported'} onClick={() => edit(p)}>
                {t('backToEdit')}
              </button>
              {p.status === 'exported' ? <small>{t('exportedStays')}</small> : <AlbumMove ids={[p.id]} current={p.album_id} />}
              <PhotoDelete ids={[p.id]} videos={p.video ? 1 : 0} />
            </li>
          ))}
        </ul>
      )}
      {items.length > shown && (
        <button type="button" className="btn" onClick={() => setShown(shown + STEP)}>
          {te('jobs.more')}
        </button>
      )}
      <Dialog
        visible={open !== null}
        onHide={() => setOpen(null)}
        header={open ? `${albumOf(open)} · ${t(open.status)}` : ''}
        style={{width: 'min(96vw, 1400px)'}}
        dismissableMask
      >
        {open && (
          <>
            {open.video ? (
              <VideoPlayer key={open.id} id={open.id} video={open.video} poster={src(open)} label={t('largeVideo')} className="gallery-video video-frame" />
            ) : (
              // eslint-disable-next-line @next/next/no-img-element -- static export, API-served image
              <img className="gallery-large" src={src(open)} alt={t('large')} />
            )}
            <div className="row">
              <button type="button" className="btn primary" disabled={open.status === 'exported'} onClick={() => edit(open)}>
                {t('backToEdit')}
              </button>
              {open.status === 'exported' && <small>{t('exportedStays')}</small>}
              <PhotoDelete ids={[open.id]} videos={open.video ? 1 : 0} onDone={() => setOpen(null)} />
            </div>
          </>
        )}
      </Dialog>
    </section>
  );
}
