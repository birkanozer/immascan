'use client';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useEffect, useState} from 'react';
import {FaceEditor} from '@/components/face-editor';
import {MetadataPanel} from '@/components/metadata-panel';
import {Link} from '@/i18n/navigation';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import type {PhotoMeta} from '@/lib/meta';

type Photo = PhotoMeta & {scan_id: string; index: number; rotation: number; orientation_unsure: boolean};

export default function Review() {
  const t = useTranslations();
  const qc = useQueryClient();
  // shortcut: first 200 photos in review only, add paging when a session holds more
  const photos = useQuery({
    queryKey: ['photos', 'review'],
    queryFn: () => api<{items: Photo[]}>('/photos?status=review&limit=200'),
  });
  const items = photos.data?.items ?? [];
  const [at, setAt] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [picked, setPicked] = useState<string[]>([]); // batch edit selection
  const i = Math.min(at, Math.max(0, items.length - 1));
  const photo = items[i];

  async function rotate(by: number) {
    if (!photo) return;
    setError(null);
    const rotation = (photo.rotation + by + 360) % 360;
    // optimistic, so a second quick press builds on the first instead of on stale data
    qc.setQueryData<{items: Photo[]}>(['photos', 'review'], (d) =>
      d && {items: d.items.map((p) => (p.id === photo.id ? {...p, rotation, orientation_unsure: false} : p))},
    );
    try {
      await api(`/photos/${photo.id}`, 'PATCH', {rotation});
      await qc.invalidateQueries({queryKey: ['faces', photo.id]}); // the boxes turned with the photo
    } catch (err) {
      setError(errorCode(err));
      await qc.invalidateQueries({queryKey: ['photos']});
    }
  }

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLElement && e.target.matches('input:not([type=range]), textarea, select')) return;
      if (e.target instanceof HTMLInputElement && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) return; // the slider owns them
      if (e.key === 'ArrowLeft') setAt(Math.max(0, i - 1));
      else if (e.key === 'ArrowRight') setAt(Math.min(items.length - 1, i + 1));
      else if (e.key === '[' || e.key === ']') rotate(e.key === ']' ? 90 : -90);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  if (photos.isError) return <p role="alert">{t(errorKey(errorCode(photos.error)))}</p>;
  if (!photos.data) return <p aria-busy="true">{t('app.loading')}</p>;
  if (!photo) return <p>{t('review.empty')}</p>;

  const src = (variant: string) => `/api/photos/${photo.id}/image?variant=${variant}&r=${photo.rotation}`;
  return (
    <section>
      <h1>{t('review.title')}</h1>
      <div className="toolbar">
        <button type="button" className="btn" onClick={() => rotate(-90)} aria-label={t('review.rotateLeft')}>
          ⟲
        </button>
        <button type="button" className="btn" onClick={() => rotate(90)} aria-label={t('review.rotateRight')}>
          ⟳
        </button>
        {photo.orientation_unsure && <span className="chip">⚠ {t('review.unsure')}</span>}
        <span className="spacer" />
        <Link href={{pathname: '/split', query: {scan: photo.scan_id}}}>{t('review.editSplit')}</Link>
      </div>
      {error && <p role="alert">{t(errorKey(error))}</p>}
      <div className="split">
        <FaceEditor key={photo.id} photoId={photo.id} before={src('original')} after={src('preview')} />
        <MetadataPanel photos={[photo]} onSaved={() => qc.invalidateQueries({queryKey: ['photos']})} />
      </div>
      <div className="toolbar">
        <button type="button" className="btn" disabled={i === 0} onClick={() => setAt(i - 1)}>
          ◀ {t('review.prev')}
        </button>
        <span aria-live="polite">{t('review.position', {n: i + 1, total: items.length})}</span>
        <button type="button" className="btn" disabled={i === items.length - 1} onClick={() => setAt(i + 1)}>
          {t('review.next')} ▶
        </button>
        <span className="spacer" />
        <small>{t('review.hint')}</small>
      </div>
      <details>
        <summary>{t('review.batch')}</summary>
        <ul className="picker">
          {items.map((p, n) => (
            <li key={p.id}>
              <label>
                <input
                  type="checkbox"
                  checked={picked.includes(p.id)}
                  onChange={(e) => setPicked(e.target.checked ? [...picked, p.id] : picked.filter((x) => x !== p.id))}
                />
                {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
                <img src={`/api/photos/${p.id}/image?variant=preview&r=${p.rotation}`} alt={t('review.pick', {n: n + 1})} />
              </label>
            </li>
          ))}
        </ul>
        {picked.length >= 2 ? (
          <MetadataPanel
            photos={items.filter((p) => picked.includes(p.id))}
            onSaved={() => qc.invalidateQueries({queryKey: ['photos']})}
          />
        ) : (
          <p>{t('review.batchHint')}</p>
        )}
      </details>
    </section>
  );
}
