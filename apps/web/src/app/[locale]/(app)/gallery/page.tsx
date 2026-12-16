'use client';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useSearchParams} from 'next/navigation';
import {useTranslations} from 'next-intl';
import {Dialog} from 'primereact/dialog';
import {Suspense, useState} from 'react';
import {AlbumMove} from '@/components/album-move';
import {useAlbumName} from '@/components/album-picker';
import {PhotoDelete} from '@/components/photo-delete';
import {useRouter} from '@/i18n/navigation';
import {useAlbums} from '@/lib/albums';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';

type Finished = {id: string; status: 'ready' | 'exported'; album_id: string; rotation: number; updated_at: string};

export default function Page() {
  return (
    <Suspense>
      <Gallery />
    </Suspense>
  );
}

/** Finished photos (ready and exported) as saved: the current render only. */
function Gallery() {
  const t = useTranslations('gallery');
  const te = useTranslations();
  const router = useRouter();
  const qc = useQueryClient();
  const name = useAlbumName();
  const albums = useAlbums();
  const [album, setAlbum] = useState(useSearchParams().get('album') ?? '');
  const [open, setOpen] = useState<Finished | null>(null);
  const [error, setError] = useState<string | null>(null);
  // shortcut: first 200 finished photos only (like Review), add paging when an install keeps more
  const photos = useQuery({
    queryKey: ['photos', 'finished', album],
    queryFn: () => api<{items: Finished[]}>(`/photos?status=ready&status=exported&limit=200${album ? `&album=${encodeURIComponent(album)}` : ''}`),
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
        <select value={album} onChange={(e) => setAlbum(e.target.value)}>
          <option value="">{t('all')}</option>
          {albums.data?.map((a) => (
            <option key={a.id} value={a.id}>
              {name(a)}
            </option>
          ))}
        </select>
      </label>
      {(error || photos.isError) && <p role="alert">{te(errorKey(error ?? errorCode(photos.error)))}</p>}
      {photos.isPending ? (
        <p aria-busy="true">{te('app.loading')}</p>
      ) : items.length === 0 ? (
        <p>{t('empty')}</p>
      ) : (
        <ul className="gallery">
          {items.map((p, n) => (
            <li key={p.id}>
              <button type="button" className="thumb" onClick={() => setOpen(p)} aria-label={t('open', {n: n + 1})}>
                {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
                <img src={src(p)} alt="" loading="lazy" />
              </button>
              <small>
                {albumOf(p)} · {t(p.status)}
              </small>
              <button type="button" className="btn" disabled={p.status === 'exported'} onClick={() => edit(p)}>
                {t('backToEdit')}
              </button>
              {p.status === 'exported' ? <small>{t('exportedStays')}</small> : <AlbumMove ids={[p.id]} current={p.album_id} />}
              <PhotoDelete ids={[p.id]} />
            </li>
          ))}
        </ul>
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
            {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
            <img className="gallery-large" src={src(open)} alt={t('large')} />
            <div className="row">
              <button type="button" className="btn primary" disabled={open.status === 'exported'} onClick={() => edit(open)}>
                {t('backToEdit')}
              </button>
              {open.status === 'exported' && <small>{t('exportedStays')}</small>}
              <PhotoDelete ids={[open.id]} onDone={() => setOpen(null)} />
            </div>
          </>
        )}
      </Dialog>
    </section>
  );
}
