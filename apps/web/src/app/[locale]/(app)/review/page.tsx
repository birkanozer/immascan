'use client';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useSearchParams} from 'next/navigation';
import {useTranslations} from 'next-intl';
import {Suspense, useEffect, useRef, useState} from 'react';
import {AlbumMove} from '@/components/album-move';
import {DustEditor} from '@/components/dust-editor';
import {FaceEditor} from '@/components/face-editor';
import {MetadataPanel} from '@/components/metadata-panel';
import {type Colour, ColourControls, type Dust, DustControls, DuplicateChip} from '@/components/restore-panel';
import {Link} from '@/i18n/navigation';
import {api, apiBytes} from '@/lib/api';
import {lutKey, sameColour} from '@/lib/colour';
import {errorCode, errorKey} from '@/lib/errors';
import type {PhotoMeta} from '@/lib/meta';

type Photo = PhotoMeta & {
  scan_id: string;
  index: number;
  rotation: number;
  orientation_unsure: boolean;
  updated_at: string;
  rendered: boolean;
  colour: Colour;
  dust: Dust;
  duplicate_of: string | null;
  duplicate_level: string | null;
  duplicate_reason: string | null;
};

const POLL_MS = 10 * 60_000; // a render on a Pi takes seconds to a minute; a long queue more

export default function Page() {
  return (
    <Suspense>
      <Review />
    </Suspense>
  );
}

function Review() {
  const t = useTranslations();
  const qc = useQueryClient();
  // polling for pending renders and dust masks: from the page's open or the last change, for
  // a while (a failed job would otherwise leave it polling for good)
  const [pendingSince, setPendingSince] = useState(() => Date.now());
  const touched = () => setPendingSince(Date.now());
  const [view, setView] = useState<'review' | 'ready'>('review'); // which photos the list shows
  // shortcut: first 200 photos of the view only, add paging when a session holds more
  const photos = useQuery({
    queryKey: ['photos', view],
    queryFn: () => api<{items: Photo[]}>(`/photos?status=${view}&limit=200`),
    refetchInterval: (q) =>
      Date.now() - pendingSince < POLL_MS && q.state.data?.items.some((p) => !p.rendered || (p.dust.enabled && !p.dust.mask)) ? 1000 : false,
  });
  const items = photos.data?.items ?? [];
  // `?photo=` (the Gallery's "Back to edit") opens on that photo until the user moves on
  const [pinned, setPinned] = useState(useSearchParams().get('photo'));
  const [index, setIndex] = useState(0);
  const pinnedAt = pinned ? items.findIndex((p) => p.id === pinned) : -1;
  const at = pinnedAt >= 0 ? pinnedAt : index;
  const setAt = (n: number) => {
    setPinned(null);
    setIndex(n);
  };
  const [error, setError] = useState<string | null>(null);
  const [picked, setPicked] = useState<string[]>([]); // batch edit selection
  const [editing, setEditing] = useState<string | null>(null); // photo id whose dust mask is open
  const [against, setAgainst] = useState<string | null>(null); // photo id compared with its duplicate
  const i = Math.min(at, Math.max(0, items.length - 1));
  const photo = items[i];
  // instant preview: unsaved (or saved, not yet rendered) colour settings drawn in the browser
  // from the server's colour table, until the render of those settings is there
  const [live, setLive] = useState<{id: string; colour: Colour} | null>(null);
  const liveColour = live && photo && live.id === photo.id && (!sameColour(live.colour, photo.colour) || !photo.rendered) ? live.colour : null;
  // a dragged Advanced slider asks for one table when it rests 100 ms, not one per step (each
  // is a parameter fit on the server); strength is blended here and needs none
  const [lutColour, setLutColour] = useState<{id: string; colour: Colour} | null>(null);
  const wanted = liveColour && photo ? `${photo.id}:${lutKey(liveColour)}` : null;
  const liveRef = useRef(liveColour);
  useEffect(() => {
    liveRef.current = liveColour;
  });
  useEffect(() => {
    if (!wanted) return;
    const timer = setTimeout(() => liveRef.current && setLutColour({id: wanted.split(':')[0], colour: liveRef.current}), 100);
    return () => clearTimeout(timer);
  }, [wanted]);
  const lutFor = lutColour && photo && lutColour.id === photo.id && liveColour?.enabled ? lutColour.colour : null;
  const lut = useQuery({
    queryKey: ['lut', photo?.id, lutFor ? lutKey(lutFor) : null],
    queryFn: async () => {
      // full strength, no CLAHE: the browser blends the strength, the render adds local contrast
      const {bytes, headers} = await apiBytes(`/photos/${photo!.id}/colour/lut`, 'POST', {...lutFor!, strength: 100, clahe: false});
      return {n: Number(headers.get('X-Lut-Size')), table: bytes};
    },
    enabled: !!lutFor?.enabled,
    staleTime: Infinity,
    gcTime: 60_000,
    // the last table of this photo stays up while the next one loads (latest wins)
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === photo?.id ? prev : undefined),
  });

  async function rotate(by: number) {
    if (!photo) return;
    setError(null);
    const rotation = (photo.rotation + by + 360) % 360;
    touched();
    setLive(null); // the preview's pixels are of the old orientation
    // optimistic, so a second quick press builds on the first instead of on stale data
    qc.setQueryData<{items: Photo[]}>(['photos', view], (d) =>
      d && {items: d.items.map((p) => (p.id === photo.id ? {...p, rotation, orientation_unsure: false, rendered: false} : p))},
    );
    try {
      await api(`/photos/${photo.id}`, 'PATCH', {rotation});
      await qc.invalidateQueries({queryKey: ['faces', photo.id]}); // the boxes turned with the photo
    } catch (err) {
      setError(errorCode(err));
      await qc.invalidateQueries({queryKey: ['photos']});
    }
  }

  async function patch(body: {colour?: Colour; dust?: Omit<Dust, 'mask'>}) {
    if (!photo) return;
    setError(null);
    touched();
    if (body.colour) setLive({id: photo.id, colour: body.colour}); // shown until its render is in
    // optimistic, so a checkbox or the slider moves at once (they show the stored settings)
    qc.setQueryData<{items: Photo[]}>(['photos', view], (d) =>
      d && {items: d.items.map((p) => (p.id === photo.id ? {...p, ...body, dust: {...p.dust, ...body.dust}, rendered: false} : p))},
    );
    try {
      const saved = await api<Photo>(`/photos/${photo.id}`, 'PATCH', body);
      qc.setQueryData<{items: Photo[]}>(['photos', view], (d) => d && {items: d.items.map((p) => (p.id === saved.id ? saved : p))});
    } catch (err) {
      setError(errorCode(err));
      if (body.colour) setLive(null); // not saved: the preview would show settings that are not
      await qc.invalidateQueries({queryKey: ['photos']});
    }
  }

  /** Ready ✓ (or back to review): the photo leaves this view and the next one shows. Never
   * waits for a date, place or names. */
  async function toggleReady() {
    if (!photo) return;
    setError(null);
    try {
      await api(`/photos/${photo.id}`, 'PATCH', {status: view === 'review' ? 'ready' : 'review'});
      setPicked([]);
      await qc.invalidateQueries({queryKey: ['photos']});
    } catch (err) {
      setError(errorCode(err));
    }
  }

  /** Batch ready / back to review for the ticked photos; all or nothing (the API refuses the lot). */
  async function batchReady() {
    setError(null);
    try {
      await api('/photos', 'PATCH', {ids: picked, status: view === 'review' ? 'ready' : 'review'});
      setPicked([]);
      await qc.invalidateQueries({queryKey: ['photos']});
    } catch (err) {
      setError(errorCode(err));
    }
  }

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (editing) return; // the dust editor is open: leaving it would drop the edits
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        toggleReady();
        return;
      }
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
  const views = (
    <div className="toolbar" role="group" aria-label={t('review.show')}>
      {(['review', 'ready'] as const).map((v) => (
        <button key={v} type="button" className="btn" aria-pressed={view === v} onClick={() => {
            setView(v);
            setPicked([]);
          }}>
          {t(v === 'review' ? 'review.showReview' : 'review.showReady')}
        </button>
      ))}
    </div>
  );
  if (!photo)
    return (
      <section>
        <h1>{t('review.title')}</h1>
        {views}
        <p>{t(view === 'review' ? 'review.empty' : 'review.emptyReady')}</p>
      </section>
    );

  const src = (variant: string) => `/api/photos/${photo.id}/image?variant=${variant}&r=${photo.rotation}`;
  const comparing = against === photo.id && photo.duplicate_of;
  return (
    <section>
      <h1>{t('review.title')}</h1>
      <div className="toolbar">
        {views}
        <button type="button" className="btn" disabled={i === 0 || !!editing} onClick={() => setAt(i - 1)}>
          ◀ {t('review.prev')}
        </button>
        <span aria-live="polite">{t('review.position', {n: i + 1, total: items.length})}</span>
        <button type="button" className="btn" disabled={i === items.length - 1 || !!editing} onClick={() => setAt(i + 1)}>
          {t('review.next')} ▶
        </button>
        <button type="button" className="btn" onClick={() => rotate(-90)} aria-label={t('review.rotateLeft')}>
          ⟲
        </button>
        <button type="button" className="btn" onClick={() => rotate(90)} aria-label={t('review.rotateRight')}>
          ⟳
        </button>
        {photo.orientation_unsure && <span className="chip">⚠ {t('review.unsure')}</span>}
        {photo.duplicate_of && photo.duplicate_level && (
          <DuplicateChip
            of={photo.duplicate_of}
            level={photo.duplicate_level}
            reason={photo.duplicate_reason}
            comparing={against === photo.id}
            onCompare={() => setAgainst(against === photo.id ? null : photo.id)}
          />
        )}
        <span className="spacer" />
        <Link href={{pathname: '/split', query: {scan: photo.scan_id}}}>{t('review.editSplit')}</Link>
      </div>
      {error && <p role="alert">{t(errorKey(error))}</p>}
      <div className="review">
        {editing === photo.id ? (
          <DustEditor
            photoId={photo.id}
            version={`${photo.updated_at}-${photo.rotation}`}
            image={src('original')}
            after={`${src('preview')}&v=${photo.updated_at}`}
            onDone={(saved) => {
              setEditing(null);
              if (saved) {
                touched();
                qc.invalidateQueries({queryKey: ['photos']});
              }
            }}
          />
        ) : (
          <FaceEditor
            key={photo.id}
            photoId={photo.id}
            before={comparing ? `/api/photos/${photo.duplicate_of}/image?variant=preview` : src('original')}
            beforeLabel={comparing ? t('restore.duplicateSide') : undefined}
            after={`${src('preview')}&v=${photo.updated_at}`}
            loupe={`/api/photos/${photo.id}/loupe?v=${photo.updated_at}-${photo.rendered}`}
            live={
              liveColour && (!liveColour.enabled || lut.data)
                ? {base: src('original'), lut: liveColour.enabled ? (lut.data ?? null) : null, strength: liveColour.enabled ? liveColour.strength / 100 : 0}
                : undefined
            }
          />
        )}
        <aside>
          {!photo.rendered && <p aria-live="polite">{t('restore.rendering')}</p>}
          <ColourControls
            key={photo.id}
            photoId={photo.id}
            colour={photo.colour}
            onChange={(colour) => patch({colour})}
            onLive={(colour) => setLive({id: photo.id, colour})}
          />
          <DustControls dust={photo.dust} editing={editing === photo.id} onChange={(dust) => patch({dust})} onEdit={() => setEditing(photo.id)} />
          <MetadataPanel photos={[photo]} onSaved={() => qc.invalidateQueries({queryKey: ['photos']})} />
          {view === 'review' && <AlbumMove key={`move-${photo.id}`} ids={[photo.id]} current={photo.album_id} />}
          <button type="button" className="btn primary" disabled={!!editing} onClick={toggleReady} aria-keyshortcuts="Control+Enter">
            {t(view === 'review' ? 'review.ready' : 'review.unready')} <small>({t('review.readyKey')})</small>
          </button>
        </aside>
      </div>
      <p>
        <small>{t('review.hint')}</small>
      </p>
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
                <img src={`/api/photos/${p.id}/image?variant=preview&r=${p.rotation}&v=${p.updated_at}`} alt={t('review.pick', {n: n + 1})} />
              </label>
            </li>
          ))}
        </ul>
        {picked.length >= 1 && (
          <button type="button" className="btn" onClick={batchReady}>
            {t(view === 'review' ? 'review.batchReady' : 'review.batchUnready', {count: picked.length})}
          </button>
        )}
        {view === 'review' && picked.length >= 1 && <AlbumMove ids={picked} />}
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
