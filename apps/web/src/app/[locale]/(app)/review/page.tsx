'use client';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useSearchParams} from 'next/navigation';
import {useTranslations} from 'next-intl';
import {Suspense, useCallback, useEffect, useMemo, useRef, useState} from 'react';
import {AlbumMove} from '@/components/album-move';
import {Compare, type Look} from '@/components/compare';
import {DustEditor} from '@/components/dust-editor';
import {type BeforeLeaveHandler, EditorContext, EditorTabs, isTabId, type TabId} from '@/components/editor-tabs';
import {useFaceEditor} from '@/components/face-editor';
import {Filmstrip} from '@/components/filmstrip';
import {MetadataPanel} from '@/components/metadata-panel';
import {PhotoDelete} from '@/components/photo-delete';
import {type Colour, ColourControls, type Dust, DustControls, DuplicateChip} from '@/components/restore-panel';
import {Link} from '@/i18n/navigation';
import {api, apiBytes} from '@/lib/api';
import {lutKey, sameColour} from '@/lib/colour';
import {errorCode, errorKey} from '@/lib/errors';
import {isInsideMap, isTypingTarget, shouldIgnoreArrowNav} from '@/lib/keyboard';
import type {PhotoMeta} from '@/lib/meta';
import {LOOK_REST_MS, previousLook, type Rested, rest} from '@/lib/looks';
import {isBatchSelection, nextPhotoAfterReady} from '@/lib/selection';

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
const RENDER_SPINNER_DELAY_MS = 300;
const TAB_STORAGE_KEY = 'immascan:review:tab';
const ORIGINAL: Look = {lut: null, strength: 0};

/** The colour table of these settings for this photo: full strength, no CLAHE (the browser blends
 * the strength, the render adds local contrast). Shared by the live preview and "Show what changed". */
const lutQuery = (photoId: string | undefined, colour: Colour | null | undefined) => ({
  queryKey: ['lut', photoId, colour?.enabled ? lutKey(colour) : null],
  queryFn: async () => {
    const {bytes, headers} = await apiBytes(`/photos/${photoId}/colour/lut`, 'POST', {...colour!, strength: 100, clahe: false});
    return {n: Number(headers.get('X-Lut-Size')), table: bytes};
  },
  staleTime: Infinity,
  gcTime: 60_000,
});
const MULTI_DISABLED_TABS: TabId[] = ['colour', 'dust', 'faces', 'crop'];

function readSavedTab(): TabId {
  try {
    const saved = typeof window !== 'undefined' ? window.sessionStorage.getItem(TAB_STORAGE_KEY) : null;
    return saved && isTabId(saved) ? saved : 'colour';
  } catch {
    return 'colour';
  }
}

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
  const searchParams = useSearchParams();
  // polling for pending renders and dust masks: from the page's open or the last change, for
  // a while (a failed job would otherwise leave it polling for good)
  const [pendingSince, setPendingSince] = useState(() => Date.now());
  const touched = useCallback(() => setPendingSince(Date.now()), []);
  const [view, setView] = useState<'review' | 'ready'>('review'); // which photos the list shows
  // shortcut: first 200 photos of the view only, add paging when a session holds more
  const photos = useQuery({
    queryKey: ['photos', view],
    queryFn: () => api<{items: Photo[]}>(`/photos?status=${view}&limit=200`),
    refetchInterval: (q) =>
      Date.now() - pendingSince < POLL_MS && q.state.data?.items.some((p) => !p.rendered || (p.dust.enabled && !p.dust.mask)) ? 1000 : false,
  });
  const items = useMemo(() => photos.data?.items ?? [], [photos.data?.items]);

  // `?photo=` (the Gallery's "Back to edit") opens on that photo until the user moves on
  const [currentId, setCurrentId] = useState<string | null>(() => searchParams.get('photo'));
  const foundAt = currentId ? items.findIndex((p) => p.id === currentId) : -1;
  const i = foundAt >= 0 ? foundAt : 0;
  const photo = items[i];

  const [tab, setTab] = useState<TabId>(readSavedTab);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [selectMode, setSelectMode] = useState(false);
  const [editing, setEditing] = useState<string | null>(null); // photo id whose dust mask is open
  const [against, setAgainst] = useState<string | null>(null); // photo id compared with its duplicate
  const [spinnerState, setSpinnerState] = useState<{key: string | null; shown: boolean}>({key: null, shown: false});

  // Drop stale selection ids after Ready or view switch
  const itemIds = useMemo(() => new Set(items.map((p) => p.id)), [items]);
  const activeSelected = useMemo(() => selected.filter((id) => itemIds.has(id)), [selected, itemIds]);
  const batchMode = isBatchSelection(activeSelected);
  const selectedPhotos = useMemo(
    () => (batchMode ? items.filter((p) => activeSelected.includes(p.id)) : []),
    [batchMode, items, activeSelected],
  );
  const effectiveTab: TabId = batchMode ? 'details' : tab;

  const openRef = useRef<{photoId: string | null; selected: string[]}>({photoId: null, selected: []});
  useEffect(() => {
    openRef.current = {photoId: photo?.id ?? null, selected: activeSelected};
  });

  // EditorContext: child panels (e.g. Details autosave) register guards checked before leaving
  const guardsRef = useRef(new Set<BeforeLeaveHandler>());
  const leavingRef = useRef(false);
  const registerBeforeLeave = useCallback((fn: BeforeLeaveHandler) => {
    guardsRef.current.add(fn);
    return () => {
      guardsRef.current.delete(fn);
    };
  }, []);
  const beforeLeave = useCallback(async (): Promise<boolean> => {
    for (const fn of guardsRef.current) {
      if (!(await fn())) return false;
    }
    return true;
  }, []);
  const editorCtx = useMemo(() => ({beforeLeave, registerBeforeLeave}), [beforeLeave, registerBeforeLeave]);

  async function guardLeave(action: () => void | Promise<void>): Promise<boolean> {
    if (leavingRef.current) return false;
    leavingRef.current = true;
    try {
      if (!(await beforeLeave())) return false;
      await action();
      return true;
    } finally {
      leavingRef.current = false;
    }
  }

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
    ...lutQuery(photo?.id, lutFor),
    enabled: !!lutFor?.enabled,
    // the last table of this photo stays up while the next one loads (latest wins)
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === photo?.id ? prev : undefined),
  });

  // "Show what changed": the look shown before the latest change against the one shown now, both
  // drawn from the original through their tables; the original when no earlier look rested.
  // shortcut: compares colour tables and strength only, so a change of local contrast (CLAHE, added by the render) alone shows no difference; compare render previews if that matters
  const [diffOn, setDiffOn] = useState(false);
  const shown = photo ? (liveColour ?? photo.colour) : null;
  const shownKey = photo && shown ? `${photo.id}:${shown.enabled ? `${lutKey(shown)}:${shown.strength}` : 'off'}` : null;
  const shownRef = useRef(shown);
  useEffect(() => {
    shownRef.current = shown;
  });
  const [rested, setRested] = useState<Rested<Colour>>([]);
  useEffect(() => {
    if (!shownKey) return;
    const timer = setTimeout(() => setRested((r) => (shownRef.current ? rest(r, shownKey, shownRef.current) : r)), LOOK_REST_MS);
    return () => clearTimeout(timer);
  }, [shownKey]);
  const previous = photo && shownKey ? previousLook(rested, photo.id, shownKey) : null;
  const fromLut = useQuery({...lutQuery(photo?.id, previous), enabled: diffOn && !!previous?.enabled});
  // the live look reuses the preview's (debounced) table, one fetch per rest; until that table is
  // the one for these settings (debounce, placeholder) the look is still loading, not "no change"
  const toLut = useQuery({...lutQuery(photo?.id, photo?.colour), enabled: diffOn && !liveColour && !!photo?.colour.enabled});
  const liveTable = liveColour && lutFor && lutKey(lutFor) === lutKey(liveColour) && !lut.isPlaceholderData ? lut.data : undefined;
  const look = (c: Colour | null, q: {data?: Look['lut']}): Look | null => (!c?.enabled ? ORIGINAL : q.data ? {lut: q.data, strength: c.strength / 100} : null);

  const faces = useFaceEditor(photo?.id ?? null, !batchMode && effectiveTab === 'faces' && !editing, photo?.rotation ?? 0);

  const renderKey = !batchMode && photo && !photo.rendered && editing !== photo.id ? `${photo.id}:${pendingSince}` : null;
  if (spinnerState.key !== renderKey) {
    setSpinnerState({key: renderKey, shown: false});
  }
  useEffect(() => {
    if (!renderKey) return;
    const timer = setTimeout(() => setSpinnerState({key: renderKey, shown: true}), RENDER_SPINNER_DELAY_MS);
    return () => clearTimeout(timer);
  }, [renderKey]);
  const showSpinner = renderKey !== null && spinnerState.key === renderKey && spinnerState.shown;

  function goToIndex(nextIdx: number) {
    if (editing || nextIdx < 0 || nextIdx >= items.length) return;
    const nextPhoto = items[nextIdx];
    if (!nextPhoto || nextPhoto.id === photo?.id) return;
    void guardLeave(() => {
      setSelected([]);
      setSelectMode(false);
      setCurrentId(nextPhoto.id);
    });
  }

  function handleFilmstripOpen(id: string) {
    if (editing) return;
    if (!itemIds.has(id)) return;
    void guardLeave(() => {
      setSelected([]);
      setSelectMode(false);
      setCurrentId(id);
    });
  }

  function handleFilmstripSelect(ids: string[], exitMode = false) {
    if (editing) return;
    void guardLeave(() => {
      setSelected(ids);
      if (exitMode) setSelectMode(false);
    });
  }

  function handleSelectModeChange(on: boolean) {
    if (editing) return;
    if (on) {
      setSelectMode(true);
      return;
    }
    if (activeSelected.length > 0) handleFilmstripSelect([], true);
    else setSelectMode(false);
  }

  async function handleTabChange(nextTab: TabId): Promise<boolean> {
    if (editing) return false;
    if (batchMode && MULTI_DISABLED_TABS.includes(nextTab)) return false;
    if (nextTab === effectiveTab) return true;
    return guardLeave(() => {
      setTab(nextTab);
      try {
        window.sessionStorage.setItem(TAB_STORAGE_KEY, nextTab);
      } catch {
        // storage unavailable
      }
    });
  }

  function switchView(nextView: 'review' | 'ready') {
    if (editing || nextView === view) return;
    void guardLeave(() => {
      setView(nextView);
      setSelected([]);
      setSelectMode(false);
      setCurrentId(null);
    });
  }

  async function rotate(by: number) {
    if (!photo || batchMode || editing) return;
    if (!(await faces.flushPending())) return;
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
      // the server may resolve keep_tone: follow it, or the preview stays drawn over the finished render
      if (body.colour) setLive((l) => (l && l.colour === body.colour ? {id: saved.id, colour: saved.colour} : l));
    } catch (err) {
      setError(errorCode(err));
      if (body.colour) setLive(null); // not saved: the preview would show settings that are not
      await qc.invalidateQueries({queryKey: ['photos']});
    }
  }

  /** Ready ✓ (or back to review): the photo leaves this view and the next one shows. Never
   * waits for a date, place or names (unless a leave guard blocks an invalid field). */
  async function toggleReady() {
    if (!photo || editing) return;
    await guardLeave(async () => {
      setError(null);
      const nextId = nextPhotoAfterReady(
        items.map((p) => p.id),
        [photo.id],
        photo.id,
      );
      try {
        await api(`/photos/${photo.id}`, 'PATCH', {status: view === 'review' ? 'ready' : 'review'});
        setSelected([]);
        setSelectMode(false);
        setCurrentId(nextId);
        qc.setQueryData<{items: Photo[]}>(['photos', view], (d) => d && {items: d.items.filter((p) => p.id !== photo.id)});
        await qc.invalidateQueries({queryKey: ['photos']});
      } catch (err) {
        setError(errorCode(err));
      }
    });
  }

  /** Photos deleted: like after Ready, the next photo shows, but only when the user is still on a
   * deleted photo (the answer can arrive after they moved on: `live` has what is open now). */
  function afterDelete(ids: string[]) {
    const gone = new Set(ids);
    const live = openRef.current;
    const left = live.selected.filter((id) => !gone.has(id));
    setSelected(left);
    if (left.length === 0 && left.length < live.selected.length) setSelectMode(false);
    setCurrentId(
      nextPhotoAfterReady(
        items.map((p) => p.id),
        ids,
        live.photoId,
      ),
    );
    qc.setQueryData<{items: Photo[]}>(['photos', view], (d) => d && {items: d.items.filter((p) => !gone.has(p.id))});
  }

  /** Batch ready / back to review for the selected photos; all or nothing (the API refuses the lot). */
  async function batchReady() {
    if (activeSelected.length === 0 || editing) return;
    await guardLeave(async () => {
      setError(null);
      const nextId = nextPhotoAfterReady(
        items.map((p) => p.id),
        activeSelected,
        photo?.id ?? null,
      );
      const gone = new Set(activeSelected);
      try {
        await api('/photos', 'PATCH', {ids: activeSelected, status: view === 'review' ? 'ready' : 'review'});
        setSelected([]);
        setSelectMode(false);
        setCurrentId(nextId);
        qc.setQueryData<{items: Photo[]}>(['photos', view], (d) => d && {items: d.items.filter((p) => !gone.has(p.id))});
        await qc.invalidateQueries({queryKey: ['photos']});
      } catch (err) {
        setError(errorCode(err));
      }
    });
  }

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (editing) return; // the dust editor is open: leaving it would drop the edits
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        if (batchMode) void batchReady();
        else void toggleReady();
        return;
      }
      if (e.defaultPrevented || isTypingTarget(e.target)) return;
      if (e.key === 'Escape' && (activeSelected.length > 0 || selectMode)) {
        handleFilmstripSelect([], true);
        return;
      }
      if (batchMode || isInsideMap(e.target)) return;
      if (shouldIgnoreArrowNav(e)) return;
      if (e.key === 'ArrowLeft') goToIndex(i - 1);
      else if (e.key === 'ArrowRight') goToIndex(i + 1);
      else if (e.key === '[' || e.key === ']') void rotate(e.key === ']' ? 90 : -90);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  if (photos.isError) return <p role="alert">{t(errorKey(errorCode(photos.error)))}</p>;
  if (!photos.data) return <p aria-busy="true">{t('app.loading')}</p>;

  const views = (
    <div className="toolbar" role="group" aria-label={t('review.show')}>
      {(['review', 'ready'] as const).map((v) => (
        <button key={v} type="button" className="btn" aria-pressed={view === v} disabled={!!editing} onClick={() => switchView(v)}>
          {t(v === 'review' ? 'review.showReview' : 'review.showReady')}
        </button>
      ))}
    </div>
  );

  if (!photo)
    return (
      <section className="editor">
        <div className="editor-top">
          <h1>{t('review.title')}</h1>
          {views}
        </div>
        <p>{t(view === 'review' ? 'review.empty' : 'review.emptyReady')}</p>
      </section>
    );

  const src = (variant: string) => `/api/photos/${photo.id}/image?variant=${variant}&r=${photo.rotation}`;
  const comparing = against === photo.id && photo.duplicate_of;
  const stripItems = items.map((p) => ({
    id: p.id,
    thumb: `/api/photos/${p.id}/image?variant=preview&r=${p.rotation}&v=${p.updated_at}`,
  }));

  const overlayChips =
    photo.orientation_unsure || (photo.duplicate_of && photo.duplicate_level) ? (
      <div className="editor-overlay-chips" onPointerDown={(e) => e.stopPropagation()}>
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
      </div>
    ) : null;

  const photoOverlay =
    overlayChips || showSpinner ? (
      <>
        {overlayChips}
        {showSpinner && (
          <span className="editor-spinner" aria-hidden="true">
            <span className="editor-spinner-ring" />
          </span>
        )}
      </>
    ) : null;

  return (
    <EditorContext.Provider value={editorCtx}>
      <section className="editor">
        <span className="sr-only" role="status">
          {showSpinner ? t('restore.rendering') : ''}
        </span>
        <div className="editor-top">
          <h1>{t('review.title')}</h1>
          {views}
          <span className="editor-pos" aria-live="polite">
            {batchMode ? t('review.selectedCount', {count: activeSelected.length}) : t('review.position', {n: i + 1, total: items.length})}
          </span>
          <span className="spacer" />
          <small className="editor-hint">{t('review.hint')}</small>
        </div>
        {error && (
          <p role="alert" className="error">
            {t(errorKey(error))}
          </p>
        )}
        <div className={batchMode ? 'editor-workspace is-multi' : 'editor-workspace'}>
          <div className="editor-stage">
            {batchMode ? (
              <ul className="editor-selection-grid" tabIndex={0} aria-label={t('review.selectedPhotos')}>
                {selectedPhotos.map((p) => {
                  const pos = items.findIndex((it) => it.id === p.id) + 1;
                  return (
                    <li key={p.id}>
                      {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
                      <img
                        src={`/api/photos/${p.id}/image?variant=preview&r=${p.rotation}&v=${p.updated_at}`}
                        alt={t('review.photoN', {n: pos})}
                        loading="lazy"
                        decoding="async"
                      />
                    </li>
                  );
                })}
              </ul>
            ) : (
              <div className="editor-photo">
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
                  <Compare
                    key={photo.id}
                    before={comparing ? `/api/photos/${photo.duplicate_of}/image?variant=preview` : src('original')}
                    beforeLabel={comparing ? t('restore.duplicateSide') : undefined}
                    after={`${src('preview')}&v=${photo.updated_at}`}
                    loupe={`/api/photos/${photo.id}/image?variant=render&v=${photo.updated_at}-${photo.rendered}`}
                    overlay={photoOverlay}
                    diff={{
                      on: diffOn,
                      toggle: () => setDiffOn((on) => !on),
                      base: `${src('original')}&v=${photo.updated_at}`, // a crop edit changes the original
                      from: previous ? look(previous, fromLut) : ORIGINAL,
                      to: liveColour ? look(liveColour, {data: liveTable}) : look(photo.colour, toLut),
                      fromOriginal: !previous,
                    }}
                    live={
                      liveColour && (!liveColour.enabled || lut.data)
                        ? {base: src('original'), lut: liveColour.enabled ? (lut.data ?? null) : null, strength: liveColour.enabled ? liveColour.strength / 100 : 0}
                        : undefined
                    }
                  >
                    {effectiveTab === 'faces' ? faces.overlay : null}
                  </Compare>
                )}
              </div>
            )}
          </div>

          <aside className="editor-panel" aria-label={t('review.tools')}>
            <EditorTabs active={effectiveTab} onChange={handleTabChange} disabled={batchMode ? MULTI_DISABLED_TABS : undefined}>
              {{
                colour: batchMode ? null : (
                  <ColourControls
                    key={photo.id}
                    photoId={photo.id}
                    colour={photo.colour}
                    onChange={(colour) => patch({colour})}
                    onLive={(colour) => setLive({id: photo.id, colour})}
                  />
                ),
                dust: batchMode ? null : (
                  <DustControls dust={photo.dust} editing={editing === photo.id} onChange={(dust) => patch({dust})} onEdit={() => setEditing(photo.id)} />
                ),
                details: (
                  <div className="editor-details">
                    <MetadataPanel
                      photos={batchMode ? selectedPhotos : [photo]}
                      mapVisible={effectiveTab === 'details'}
                      onSaved={(saved) => {
                        const byId = new Map(saved.map((m) => [m.id, m]));
                        qc.setQueryData<{items: Photo[]}>(['photos', view], (d) =>
                          d && {items: d.items.map((p) => (byId.has(p.id) ? {...p, ...byId.get(p.id)!} : p))},
                        );
                        void qc.invalidateQueries({queryKey: ['photos']});
                      }}
                    />
                    {batchMode ? (
                      <AlbumMove
                        key={`move-${activeSelected.join(',')}`}
                        ids={activeSelected}
                        current={selectedPhotos.length === 1 ? selectedPhotos[0].album_id : undefined}
                      />
                    ) : (
                      <AlbumMove key={`move-${photo.id}`} ids={[photo.id]} current={photo.album_id} />
                    )}
                    <PhotoDelete
                      key={`delete-${batchMode ? activeSelected.join(',') : photo.id}`}
                      ids={batchMode ? activeSelected : [photo.id]}
                      onDone={() => afterDelete(batchMode ? activeSelected : [photo.id])}
                    />
                  </div>
                ),
                faces: batchMode ? null : faces.panel,
                crop: batchMode ? null : (
                  <div className="editor-crop">
                    <fieldset className="panel">
                      <legend>{t('review.rotate')}</legend>
                      <div className="toolbar">
                        <button type="button" className="btn" disabled={!!editing} onClick={() => rotate(-90)} aria-keyshortcuts="[">
                          ⟲ {t('review.rotateLeft')}
                        </button>
                        <button type="button" className="btn" disabled={!!editing} onClick={() => rotate(90)} aria-keyshortcuts="]">
                          ⟳ {t('review.rotateRight')}
                        </button>
                      </div>
                    </fieldset>
                    <p className="editor-subhint">
                      <small>{t('review.cropHint')}</small>
                    </p>
                    <Link className="btn" href={{pathname: '/split', query: {scan: photo.scan_id}}}>
                      {t('review.editSplit')}
                    </Link>
                  </div>
                ),
              }}
            </EditorTabs>
          </aside>

          <div className="editor-strip">
            <Filmstrip
              items={stripItems}
              current={photo.id}
              selected={activeSelected}
              selectMode={selectMode}
              onSelectModeChange={handleSelectModeChange}
              onOpen={handleFilmstripOpen}
              onSelect={(ids) => handleFilmstripSelect(ids)}
            />
          </div>

          <div className="editor-actions">
            <button
              type="button"
              className="btn editor-nav-btn"
              disabled={batchMode || i === 0 || !!editing}
              onClick={() => goToIndex(i - 1)}
              aria-label={t('review.prev')}
            >
              ‹
            </button>
            <button
              type="button"
              className="btn primary editor-ready-btn"
              disabled={!!editing}
              onClick={batchMode ? batchReady : toggleReady}
              aria-label={
                batchMode
                  ? t(view === 'review' ? 'review.batchReady' : 'review.batchUnready', {count: activeSelected.length})
                  : undefined
              }
              aria-keyshortcuts="Control+Enter"
            >
              {batchMode ? (
                <>
                  <span className="editor-batch-full">
                    {t(view === 'review' ? 'review.batchReady' : 'review.batchUnready', {count: activeSelected.length})}
                  </span>
                  <span className="editor-batch-short" aria-hidden="true">
                    {t(view === 'review' ? 'review.batchReadyShort' : 'review.batchUnreadyShort', {count: activeSelected.length})}
                  </span>
                </>
              ) : (
                <>
                  {t(view === 'review' ? 'review.ready' : 'review.unready')}{' '}
                  <small className="editor-ready-key">({t('review.readyKey')})</small>
                </>
              )}
            </button>
            <button
              type="button"
              className="btn editor-nav-btn"
              disabled={batchMode || i === items.length - 1 || !!editing}
              onClick={() => goToIndex(i + 1)}
              aria-label={t('review.next')}
            >
              ›
            </button>
          </div>
        </div>
      </section>
    </EditorContext.Provider>
  );
}
