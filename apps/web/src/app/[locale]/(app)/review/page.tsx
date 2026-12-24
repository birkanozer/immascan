'use client';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useSearchParams} from 'next/navigation';
import {useLocale, useTranslations} from 'next-intl';
import {Suspense, useCallback, useEffect, useMemo, useRef, useState} from 'react';
import {AlbumMove} from '@/components/album-move';
import {Compare, type DiffSide} from '@/components/compare';
import {useDiscText} from '@/components/disc-text';
import {DustEditor} from '@/components/dust-editor';
import {type BeforeLeaveHandler, EditorContext, EditorTabs, isTabId, type TabId} from '@/components/editor-tabs';
import {Err} from '@/components/err';
import {useFaceEditor} from '@/components/face-editor';
import {Filmstrip} from '@/components/filmstrip';
import {MetadataPanel} from '@/components/metadata-panel';
import {OverlayBadge} from '@/components/overlay-badge';
import {PhotoDelete} from '@/components/photo-delete';
import {type Colour, ColourControls, type Dust, DustControls, DuplicateChip} from '@/components/restore-panel';
import {VideoFaces} from '@/components/video-faces';
import {VideoBadge, VideoFacts, VideoStage} from '@/components/video-stage';
import {Link} from '@/i18n/navigation';
import {api, apiAll, apiBytes, ApiError, batchIds} from '@/lib/api';
import {lutKey, sameColour} from '@/lib/colour';
import type {Disc} from '@/lib/discs';
import {errorCode} from '@/lib/errors';
import {isInsideMap, isTypingTarget, shouldIgnoreArrowNav} from '@/lib/keyboard';
import type {PhotoMeta} from '@/lib/meta';
import {compareLabels} from '@/lib/look-diff';
import {
  clearGeometryPending,
  type CompareSource,
  confirmedGeometry,
  frozenLook,
  isOriginalLook,
  keepPlaceholder,
  LOOK_REST_MS,
  leftSide,
  lookKey,
  markGeometryPending,
  needsColourTable,
  needsLutPreview,
  needsServerPreview,
  type PinnedLook,
  PREVIEW_CACHE_MAX,
  photoGeometry,
  pinLook,
  previewLookKey,
  previousLook,
  type Rested,
  resolveDiffSide,
  rest,
  resolvePin,
  resolveRested,
  staleCacheEntries,
  syncCompareSource,
  syncPin,
  syncPreviewTarget,
} from '@/lib/looks';
import {mergeTurned, photosPath} from '@/lib/review';
import {isBatchSelection, nextPhotoAfterReady, reviewPollMs} from '@/lib/selection';
import {looking, type Video, withLength} from '@/lib/video';

type Photo = PhotoMeta & {
  scan_id: string | null; // null: from a disc (`original`)
  index: number;
  rotation: number;
  deskew_deg: number;
  rect?: Partial<{cx: number; cy: number; w: number; h: number; angle: number}>;
  orientation_unsure: boolean;
  updated_at: string;
  rendered: boolean;
  colour: Colour;
  dust: Dust;
  duplicate_of: string | null;
  duplicate_level: string | null;
  duplicate_reason: string | null;
  video: Video | null; // null: a photo
};

const VIDEO_POLL_MS = 3000; // the open video while it is looked through
const POLL_MS = 10 * 60_000; // a render on a Pi takes seconds to a minute; a long queue more
const RENDER_SPINNER_DELAY_MS = 300;
const TAB_STORAGE_KEY = 'immascan:review:tab';

const bytesToDataUrl = (bytes: Uint8Array, mime: string): Promise<string> =>
  new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error ?? new Error('preview_decode'));
    reader.readAsDataURL(new Blob([bytes.slice()], {type: mime}));
  });

/** The colour table of these settings for this photo: full strength, no CLAHE (the browser blends
 * the strength, the render adds local contrast). Shared by the live preview and "Show what changed". */
const lutQuery = (photoId: string | undefined, geometry: string, colour: Colour | null | undefined) => ({
  queryKey: ['lut', photoId, geometry, colour?.enabled ? lutKey(colour) : null],
  queryFn: async ({signal}: {signal: AbortSignal}) => {
    const {bytes, headers} = await apiBytes(
      `/photos/${photoId}/colour/lut`,
      'POST',
      {...colour!, strength: 100, clahe: false},
      signal,
    );
    return {n: Number(headers.get('X-Lut-Size')), table: bytes};
  },
  staleTime: Infinity,
  gcTime: 60_000,
});

/** Preview-size JPEG for looks with local contrast (CLAHE): cached per photo, geometry and look. */
const previewQuery = (photoId: string | undefined, geometry: string | null, colour: Colour | null | undefined) => ({
  queryKey: ['colour-preview', photoId, geometry, colour?.enabled ? previewLookKey(colour) : null],
  queryFn: async ({signal}: {signal: AbortSignal}) => {
    const {enabled, strength, clahe, advanced, preset, keep_tone} = colour!;
    const {bytes} = await apiBytes(
      `/photos/${photoId}/colour/preview`,
      'POST',
      {
        enabled,
        strength,
        clahe,
        advanced,
        preset,
        keep_tone,
      },
      signal,
    );
    return bytesToDataUrl(bytes, 'image/jpeg');
  },
  staleTime: Infinity,
  gcTime: 60_000,
});
const MULTI_DISABLED_TABS: TabId[] = ['colour', 'dust', 'faces', 'crop'];
const NOT_FOR_VIDEO: TabId[] = ['colour', 'dust', 'crop'];

function readSavedTab(): TabId {
  try {
    const saved = typeof window !== 'undefined' ? window.sessionStorage.getItem(TAB_STORAGE_KEY) : null;
    return saved && isTabId(saved) ? saved : 'colour';
  } catch {
    return 'colour';
  }
}

/** One photo; null when it is gone. */
const loadPhoto = (id: string): Promise<Photo | null> =>
  api<Photo>(`/photos/${id}`).catch((err) => {
    if (err instanceof ApiError && err.status === 404) return null;
    throw err;
  });

export default function Page() {
  return (
    <Suspense>
      <FromUrl />
    </Suspense>
  );
}

/** `?photo=` (the Gallery's "Back to edit"), `?disc=` and `&unsure=1` (a disc's page): another list starts afresh. */
function FromUrl() {
  const params = useSearchParams();
  const [disc, unsure] = [params.get('disc'), params.get('unsure') === '1'];
  return <Review key={`${disc} ${unsure}`} start={params.get('photo')} disc={disc} unsure={unsure} />;
}

/** Which photos of a disc the list shows, with the way back to all of them. */
function DiscFilter({id, unsure}: {id: string; unsure: boolean}) {
  const t = useTranslations('review');
  const text = useDiscText();
  const disc = useQuery({queryKey: ['disc', id], queryFn: () => api<Disc>(`/discs/${id}`), retry: false});
  if (disc.isPending) return null;
  return (
    <p className="hint">
      {disc.data ? t(unsure ? 'discUnsure' : 'disc', {name: text.name(disc.data)}) : t('discGone')} <Link href="/review">{t('allPhotos')}</Link>
    </p>
  );
}

function Review({start, disc, unsure}: {start: string | null; disc: string | null; unsure: boolean}) {
  const t = useTranslations();
  const locale = useLocale();
  const qc = useQueryClient();
  // polling for pending renders and dust masks: from the page's open or the last change, for
  // a while (a failed job would otherwise leave it polling for good)
  const [pendingSince, setPendingSince] = useState(() => Date.now());
  const touched = useCallback(() => setPendingSince(Date.now()), []);
  const [view, setView] = useState<'review' | 'ready'>('review'); // which photos the list shows
  const [pendingRotations, setPendingRotations] = useState<Record<string, number>>({});
  const rotating = Object.keys(pendingRotations).length > 0;
  const listKey = useMemo(() => ['photos', view, disc, unsure], [view, disc, unsure]);
  const photos = useQuery({
    queryKey: listKey,
    queryFn: async ({queryKey}) => {
      const page = await apiAll<Photo>(photosPath(view, disc, unsure));
      return unsure ? {items: await mergeTurned(page.items, qc.getQueryData<{items: Photo[]}>(queryKey)?.items, loadPhoto)} : page;
    },
    gcTime: unsure ? 0 : undefined, // opened again, it has only those that are still unsure
    refetchInterval: (q) => reviewPollMs(q.state.data?.items, rotating, Date.now() - pendingSince, POLL_MS),
  });
  const items = useMemo(() => photos.data?.items ?? [], [photos.data?.items]);

  // "Accept all" makes a disc's photos Ready, so a link from its page shows those when none waits here; of the
  // photos that may be sideways also when the last one waiting here is done
  const [follow, setFollow] = useState(disc !== null);
  if (follow && photos.data && (items.length === 0 || !unsure)) {
    setFollow(false);
    if (items.length === 0 && view === 'review') setView('ready');
  }

  // `?photo=` opens on that photo until the user moves on
  const [currentId, setCurrentId] = useState<string | null>(start);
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
  const video = photo?.video ?? null;
  const effectiveTab: TabId = batchMode || (video && NOT_FOR_VIDEO.includes(tab)) ? 'details' : tab;

  // the list is not polled for as long as a film can take; this also draws the search's progress
  useQuery({
    queryKey: ['video', photo?.id],
    queryFn: async () => {
      const now = await loadPhoto(photo!.id);
      // only this: the rest may have an edit that is being saved
      if (now) qc.setQueryData<{items: Photo[]}>(listKey, (d) => d && {items: d.items.map((p) => (p.id === now.id ? {...p, video: now.video} : p))});
      if (!looking(now?.video)) await qc.invalidateQueries({queryKey: ['photos']}); // it may have a better picture
      return now?.video ?? null;
    },
    enabled: looking(video),
    refetchInterval: VIDEO_POLL_MS,
    gcTime: 0,
  });

  const openRef = useRef<{photoId: string | null; selected: string[]}>({photoId: null, selected: []});
  useEffect(() => {
    openRef.current = {photoId: photo?.id ?? null, selected: activeSelected};
  });

  // EditorContext: child panels (e.g. Details autosave) register guards checked before leaving
  const guardsRef = useRef(new Set<BeforeLeaveHandler>());
  const leavingRef = useRef<Promise<boolean> | null>(null);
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
    const leaving = (async () => {
      if (!(await beforeLeave())) return false;
      await action();
      return true;
    })();
    leavingRef.current = leaving;
    try {
      return await leaving;
    } finally {
      leavingRef.current = null;
    }
  }

  const geometry = photo ? photoGeometry(photo) : '';
  const previewGeometry = confirmedGeometry(photo?.id, geometry, pendingRotations);

  // instant preview: unsaved (or saved, not yet rendered) colour settings drawn in the browser
  // from the server's colour table, until the render of those settings is there
  const [live, setLive] = useState<{id: string; colour: Colour} | null>(null);
  const liveColour = live && photo && live.id === photo.id && (!sameColour(live.colour, photo.colour) || !photo.rendered) ? live.colour : null;
  // a dragged Advanced slider asks for one table when it rests 100 ms, not one per step (each
  // is a parameter fit on the server); strength is blended here and needs none
  const [lutColour, setLutColour] = useState<{id: string; geometry: string; colour: Colour} | null>(null);
  // looks with local contrast too: their colour table shows while the server preview loads
  const liveNeedsLut = needsColourTable(liveColour);
  const syncedLutColour = syncPreviewTarget(lutColour, photo?.id, geometry, liveNeedsLut);
  if (lutColour !== syncedLutColour) {
    setLutColour(syncedLutColour);
  }
  const wanted = liveNeedsLut && photo ? `${photo.id}:${geometry}:${lutKey(liveColour!)}` : null;
  const liveRef = useRef<{id: string; geometry: string; colour: Colour} | null>(null);
  useEffect(() => {
    liveRef.current = photo && liveColour ? {id: photo.id, geometry, colour: liveColour} : null;
  });
  useEffect(() => {
    if (!wanted) return;
    const timer = setTimeout(() => liveRef.current && setLutColour(liveRef.current), 100);
    return () => clearTimeout(timer);
  }, [wanted]);
  const lutFor = syncedLutColour ? syncedLutColour.colour : null;
  const lut = useQuery({
    ...lutQuery(photo?.id, geometry, lutFor),
    enabled: !!lutFor?.enabled,
    // the last table of this photo stays up while the next one loads (latest wins),
    // but drops when LUT preview turns off so switching back never flashes a stale preset
    placeholderData: (prev, prevQuery) =>
      keepPlaceholder(Boolean(lutFor), prevQuery?.queryKey, photo?.id, geometry) ? prev : undefined,
  });

  // A/B compare sources (Original / Pinned A / Before last change) and "Show what changed" diff map.
  // Pinned A clears automatically on photo switch or rotation/crop change via syncPin; compareSource
  // resets to 'original' on photo switch so 'before' never leaks onto the next photo's first edit.
  const [diffOn, setDiffOn] = useState(false);
  const [sourceState, setSourceState] = useState<{photoId: string | null; source: CompareSource}>({
    photoId: null,
    source: 'original',
  });
  const [pinned, setPinned] = useState<PinnedLook<Colour> | null>(null);
  const curPhotoId = photo?.id ?? null;
  const syncedPin = photo ? syncPin(pinned, photo.id, geometry) : null;
  if (pinned && syncedPin !== pinned) {
    setPinned(null);
  }
  const compareSource = syncCompareSource(sourceState.source, sourceState.photoId, curPhotoId, syncedPin !== null);
  if (sourceState.photoId !== curPhotoId || sourceState.source !== compareSource) {
    setSourceState({photoId: curPhotoId, source: compareSource});
  }
  const setCompareSource = (source: CompareSource) => setSourceState({photoId: curPhotoId, source});

  const shown = photo ? (liveColour ?? photo.colour) : null;
  const shownKey = photo && shown ? `${photo.id}:${lookKey(shown)}` : null;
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

  const hasBefore = Boolean(photo && shownKey && previousLook(rested, photo.id, shownKey) !== null);
  const resolvedLeft =
    photo && shownKey
      ? leftSide(compareSource, {photoId: photo.id, geometry, shownKey, rested, pinned: syncedPin})
      : ({kind: 'original', look: null} as const);
  const leftLook = resolvedLeft.look;
  const comparingDuplicate = Boolean(photo && against === photo.id && photo.duplicate_of);

  // Left side look: instant LUT when colour-only, or server preview when local contrast (CLAHE) is on
  const leftNeedsPreview = !comparingDuplicate && needsServerPreview(leftLook);
  const leftNeedsLut = !comparingDuplicate && needsLutPreview(leftLook);
  const leftLut = useQuery({...lutQuery(photo?.id, geometry, leftLook), enabled: Boolean(photo && leftNeedsLut)});
  const leftPreview = useQuery({
    ...previewQuery(photo?.id, previewGeometry, leftLook),
    enabled: Boolean(photo && previewGeometry && leftNeedsPreview),
  });

  // Right side ("Now"): instant LUT when colour-only; debounced server preview when local contrast is on
  const rightNeedsServerPreview = Boolean(
    photo && shown && needsServerPreview(shown) && (liveColour !== null || !photo.rendered || (diffOn && !comparingDuplicate)),
  );
  const wantRightPreview =
    rightNeedsServerPreview && photo && shown && previewGeometry
      ? `${photo.id}:${previewGeometry}:${previewLookKey(shown)}`
      : null;
  const [previewColour, setPreviewColour] = useState<{id: string; geometry: string; colour: Colour} | null>(null);
  const syncedPreviewColour = syncPreviewTarget(previewColour, photo?.id, previewGeometry, rightNeedsServerPreview);
  if (previewColour !== syncedPreviewColour) {
    setPreviewColour(syncedPreviewColour);
  }
  const rightTargetRef = useRef<{id: string; geometry: string; colour: Colour} | null>(null);
  useEffect(() => {
    rightTargetRef.current = photo && shown && previewGeometry ? {id: photo.id, geometry: previewGeometry, colour: shown} : null;
  });
  useEffect(() => {
    if (!wantRightPreview) return;
    const timer = setTimeout(() => {
      if (rightTargetRef.current) setPreviewColour(rightTargetRef.current);
    }, 120);
    return () => clearTimeout(timer);
  }, [wantRightPreview]);
  const rightPreviewFor = syncedPreviewColour ? syncedPreviewColour.colour : null;
  const rightPreview = useQuery({
    ...previewQuery(photo?.id, previewGeometry, rightPreviewFor),
    enabled: Boolean(photo && previewGeometry && rightPreviewFor && wantRightPreview),
    // a cleared target (local contrast off or rotating) drops the old image instead of keeping it
    placeholderData: (prev, prevQuery) =>
      keepPlaceholder(Boolean(rightPreviewFor), prevQuery?.queryKey, photo?.id, previewGeometry) ? prev : undefined,
  });
  // Cap inactive server-preview JPEG cache entries so slider drags never grow memory unboundedly
  useEffect(() => {
    const inactive = qc
      .getQueryCache()
      .findAll({queryKey: ['colour-preview'], type: 'inactive'})
      .map((q) => ({queryKey: q.queryKey, updatedAt: q.state.dataUpdatedAt}));
    for (const stale of staleCacheEntries(inactive, PREVIEW_CACHE_MAX)) {
      qc.removeQueries({queryKey: stale.queryKey, exact: true});
    }
  }, [qc, rightPreview.dataUpdatedAt, leftPreview.dataUpdatedAt]);

  const rightPreviewKeyMatches = Boolean(shown && rightPreviewFor && previewLookKey(rightPreviewFor) === previewLookKey(shown));
  const rightPreviewMatches = Boolean(rightPreviewKeyMatches && !rightPreview.isPlaceholderData && rightPreview.data);
  const rightPreviewFailed = Boolean(rightPreviewKeyMatches && rightPreview.isError);
  const rightPreviewPending = Boolean(
    rightNeedsServerPreview && (liveColour !== null || !photo?.rendered) && !rightPreviewMatches && !rightPreviewFailed,
  );

  // Saved colour-only right side LUT for "Show what changed" when no live edit is active
  const toLut = useQuery({
    ...lutQuery(photo?.id, geometry, photo?.colour),
    enabled: Boolean(!comparingDuplicate && diffOn && !liveColour && needsLutPreview(photo?.colour ?? null)),
  });
  const liveTable = liveColour && lutFor && lutKey(lutFor) === lutKey(liveColour) && !lut.isPlaceholderData ? lut.data : undefined;
  const liveLutFailed = Boolean(liveColour && lutFor && lutKey(lutFor) === lutKey(liveColour) && lut.isError);

  const diffFrom: DiffSide | null = resolveDiffSide(leftLook, leftPreview, leftLut);
  const diffTo: DiffSide | null = resolveDiffSide(
    shown,
    {data: rightPreviewMatches ? rightPreview.data : undefined, isError: rightPreviewFailed},
    liveColour ? {data: liveTable, isError: liveLutFailed} : toLut,
  );

  // a held preset button shows that preset on the right side without saving it; kept apart from
  // `live` so a peek never rests into "Before last change" or the +N list
  const [peek, setPeek] = useState<{id: string; colour: Colour} | null>(null);
  const peekLook = peek && photo && peek.id === photo.id ? peek.colour : null;
  const peekLut = useQuery({...lutQuery(photo?.id, geometry, peekLook), enabled: Boolean(photo && needsColourTable(peekLook))});
  const peekPreview = useQuery({
    ...previewQuery(photo?.id, previewGeometry, peekLook),
    enabled: Boolean(photo && previewGeometry && needsServerPreview(peekLook)),
  });

  const faces = useFaceEditor(video ? null : (photo?.id ?? null), !batchMode && effectiveTab === 'faces' && !editing, photo?.rotation ?? 0);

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

  async function switchView(nextView: 'review' | 'ready') {
    if (editing || nextView === view) return;
    await leavingRef.current?.catch(() => false); // a status change still loads the list: wait, do not drop the click
    void guardLeave(() => {
      setFollow(false);
      setView(nextView);
      setSelected([]);
      setSelectMode(false);
      setCurrentId(null);
    });
  }

  async function rotate(by: number) {
    if (!photo || video || batchMode || editing) return;
    if (!(await faces.flushPending())) return;
    setError(null);
    const rotation = (photo.rotation + by + 360) % 360;
    touched();
    setLive(null); // the preview's pixels are of the old orientation
    setPendingRotations((m) => markGeometryPending(m, photo.id));
    void qc.cancelQueries({queryKey: ['colour-preview', photo.id]});
    await qc.cancelQueries({queryKey: ['photos']}); // a poll in flight would land over the optimistic turn
    // optimistic, so a second quick press builds on the first instead of on stale data
    qc.setQueryData<{items: Photo[]}>(listKey, (d) =>
      d && {items: d.items.map((p) => (p.id === photo.id ? {...p, rotation, orientation_unsure: false, rendered: false} : p))},
    );
    try {
      await api(`/photos/${photo.id}`, 'PATCH', {rotation});
      await qc.invalidateQueries({queryKey: ['faces', photo.id]}); // the boxes turned with the photo
    } catch (err) {
      setError(errorCode(err));
      await qc.invalidateQueries({queryKey: ['photos']});
    } finally {
      setPendingRotations((m) => clearGeometryPending(m, photo.id));
    }
  }

  async function patch(body: {colour?: Colour; dust?: Omit<Dust, 'mask'>}) {
    if (!photo) return;
    setError(null);
    touched();
    if (body.colour) setLive({id: photo.id, colour: body.colour}); // shown until its render is in
    // optimistic, so a checkbox or the slider moves at once (they show the stored settings)
    qc.setQueryData<{items: Photo[]}>(listKey, (d) =>
      d && {items: d.items.map((p) => (p.id === photo.id ? {...p, ...body, dust: {...p.dust, ...body.dust}, rendered: false} : p))},
    );
    try {
      const saved = await api<Photo>(`/photos/${photo.id}`, 'PATCH', body);
      qc.setQueryData<{items: Photo[]}>(listKey, (d) => d && {items: d.items.map((p) => (p.id === saved.id ? saved : p))});
      // the server may resolve keep_tone: follow it, or the preview stays drawn over the finished render;
      // seed the resolved cache entry from the unresolved one so no redundant preview/LUT request fires
      if (body.colour) {
        if (body.colour.keep_tone === null && saved.colour.keep_tone !== null) {
          const g = photoGeometry(saved);
          const cachedPreview = qc.getQueryData<string>(['colour-preview', saved.id, g, previewLookKey(body.colour)]);
          if (cachedPreview) qc.setQueryData(['colour-preview', saved.id, g, previewLookKey(saved.colour)], cachedPreview);
          const cachedLut = qc.getQueryData(['lut', saved.id, g, lutKey(body.colour)]);
          if (cachedLut) qc.setQueryData(['lut', saved.id, g, lutKey(saved.colour)], cachedLut);
        }
        // the same edit: its resolved look replaces the rested one instead of counting as a step
        const from = `${photo.id}:${lookKey(body.colour)}`;
        setRested((r) => resolveRested(r, from, `${saved.id}:${lookKey(saved.colour)}`, saved.colour));
        setPinned((p) => resolvePin(p, saved.id, body.colour!, saved.colour));
        setLive((l) => (l && l.colour === body.colour ? {id: saved.id, colour: saved.colour} : l));
      }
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
        qc.setQueryData<{items: Photo[]}>(listKey, (d) => d && {items: d.items.filter((p) => p.id !== photo.id)});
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
    qc.setQueryData<{items: Photo[]}>(listKey, (d) => d && {items: d.items.filter((p) => !gone.has(p.id))});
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
        await api('/photos', 'PATCH', {...batchIds(activeSelected), status: view === 'review' ? 'ready' : 'review'});
        setSelected([]);
        setSelectMode(false);
        setCurrentId(nextId);
        qc.setQueryData<{items: Photo[]}>(listKey, (d) => d && {items: d.items.filter((p) => !gone.has(p.id))});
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

  if (photos.isError) return <Err error={photos.error} />;
  if (!photos.data) return <p aria-busy="true">{t('app.loading')}</p>;

  const views = (
    <div className="toolbar" role="group" aria-label={t('review.show')}>
      {(['review', 'ready'] as const).map((v) => (
        <button key={v} type="button" className="btn" aria-pressed={view === v} disabled={!!editing} onClick={() => void switchView(v)}>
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
        {disc && <DiscFilter id={disc} unsure={unsure} />}
        <p>{t(view === 'review' ? 'review.empty' : 'review.emptyReady')}</p>
      </section>
    );

  const src = (variant: string) => `/api/photos/${photo.id}/image?variant=${variant}&r=${photo.rotation}`;
  const originalSrc = `${src('original')}&g=${encodeURIComponent(geometry)}`;
  const comparing = comparingDuplicate;
  const rightLook = peekLook ?? shown;
  const leftSideVisual =
    comparing || isOriginalLook(leftLook)
      ? undefined
      : needsServerPreview(leftLook)
        ? {image: leftPreview.data, pending: leftPreview.isPending && !leftPreview.isError}
        : leftLut.data
          ? {live: {base: originalSrc, lut: leftLut.data, strength: leftLook!.strength / 100}}
          : undefined;
  const liveLut = liveColour && lut.data ? {base: originalSrc, lut: lut.data, strength: liveColour.strength / 100} : undefined;
  const peekVisual = peekLook
    ? {
        image: needsServerPreview(peekLook) ? peekPreview.data : undefined,
        live: isOriginalLook(peekLook) ? {base: originalSrc, lut: null, strength: 0} : peekLut.data ? {base: originalSrc, lut: peekLut.data, strength: peekLook.strength / 100} : undefined,
        pending: needsServerPreview(peekLook) ? !peekPreview.data && !peekPreview.isError : !isOriginalLook(peekLook) && !peekLut.data && !peekLut.isError,
      }
    : undefined;
  const rightSideVisual =
    peekVisual ??
    (shown && needsServerPreview(shown) && (liveColour !== null || !photo.rendered)
      ? // until the preview is in, the look's colour table, not the older saved render
        {image: rightPreview.data, pending: rightPreviewPending, live: rightPreview.data ? undefined : liveLut}
      : liveColour && isOriginalLook(liveColour)
        ? {live: {base: originalSrc, lut: null, strength: 0}}
        : liveLut
          ? {live: liveLut}
          : undefined);
  const handlePin = () => {
    if (!shown) return;
    setPinned(pinLook(photo.id, geometry, frozenLook(shown))); // A stays as pinned whatever changes later
    setCompareSource('pinned');
  };
  const stripItems = items.map((p) => ({
    id: p.id,
    thumb: `/api/photos/${p.id}/image?variant=preview&r=${p.rotation}&v=${p.updated_at}`,
    video: p.video,
  }));

  const overlayChips =
    photo.orientation_unsure || photo.original?.damaged || (photo.duplicate_of && photo.duplicate_level) ? (
      <div className="editor-overlay-chips" onPointerDown={(e) => e.stopPropagation()}>
        {photo.orientation_unsure && <OverlayBadge short={t('review.unsureShort')} label={t('review.unsure')}>{t('review.unsure')}</OverlayBadge>}
        {photo.original?.damaged && <OverlayBadge short={t('review.partly')} label={t('review.partly')}>{t('review.partly')}</OverlayBadge>}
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
          <small className="editor-hint">{t(video && !batchMode ? 'review.hintVideo' : 'review.hint')}</small>
        </div>
        {disc && <DiscFilter id={disc} unsure={unsure} />}
        <Err error={error} />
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
                        alt={p.video ? withLength(t('review.videoN', {n: pos}), p.video, locale) : t('review.photoN', {n: pos})}
                        loading="lazy"
                        decoding="async"
                      />
                      {p.video && <VideoBadge video={p.video} />}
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
                    image={originalSrc}
                    after={`${src('preview')}&v=${photo.updated_at}`}
                    onDone={(saved) => {
                      setEditing(null);
                      if (saved) {
                        touched();
                        qc.invalidateQueries({queryKey: ['photos']});
                      }
                    }}
                  />
                ) : video ? (
                  <VideoStage key={photo.id} id={photo.id} video={video} poster={`${src('preview')}&v=${photo.updated_at}`} label={t('review.videoN', {n: i + 1})} />
                ) : (
                  <Compare
                    key={`${photo.id}:${comparing}`}
                    before={comparing ? `/api/photos/${photo.duplicate_of}/image?variant=preview` : originalSrc}
                    beforeLabel={comparing ? t('restore.duplicateSide') : undefined}
                    after={`${src('preview')}&v=${photo.updated_at}`}
                    loupe={`/api/photos/${photo.id}/image?variant=render&v=${photo.updated_at}-${photo.rendered}`}
                    overlay={photoOverlay}
                    leftVisual={leftSideVisual}
                    rightVisual={rightSideVisual}
                    ab={
                      comparing
                        ? undefined
                        : {
                            activeSource: resolvedLeft.kind,
                            onSourceChange: setCompareSource,
                            hasPin: syncedPin !== null,
                            hasBefore,
                            onPin: handlePin,
                            ...compareLabels(leftLook, rightLook),
                          }
                    }
                    diff={
                      comparing
                        ? undefined
                        : {
                            on: diffOn,
                            toggle: () => setDiffOn((on) => !on),
                            base: originalSrc,
                            from: diffFrom,
                            to: diffTo,
                            pair: resolvedLeft.kind,
                          }
                    }
                  >
                    {effectiveTab === 'faces' ? faces.overlay : null}
                  </Compare>
                )}
              </div>
            )}
          </div>

          <aside className="editor-panel" aria-label={t('review.tools')}>
            <EditorTabs active={effectiveTab} onChange={handleTabChange} disabled={batchMode ? MULTI_DISABLED_TABS : undefined} hidden={video && !batchMode ? NOT_FOR_VIDEO : undefined}>
              {{
                colour: batchMode ? null : (
                  <ColourControls
                    key={photo.id}
                    photoId={photo.id}
                    master={JSON.stringify(photo.rect ?? null)}
                    colour={photo.colour}
                    onChange={(colour) => patch({colour})}
                    onLive={(colour) => setLive({id: photo.id, colour})}
                    onPeek={(colour) => setPeek(colour && {id: photo.id, colour})}
                  />
                ),
                dust: batchMode ? null : (
                  <DustControls dust={photo.dust} editing={editing === photo.id} onChange={(dust) => patch({dust})} onEdit={() => setEditing(photo.id)} />
                ),
                details: (
                  <div className="editor-details">
                    {video && !batchMode && <VideoFacts video={video} name={photo.original?.name ?? ''} damaged={photo.original?.damaged ?? false} />}
                    <MetadataPanel
                      photos={batchMode ? selectedPhotos : [photo]}
                      mapVisible={effectiveTab === 'details'}
                      onSaved={(saved) => {
                        const byId = new Map(saved.map((m) => [m.id, m]));
                        qc.setQueryData<{items: Photo[]}>(listKey, (d) =>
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
                      videos={(batchMode ? selectedPhotos : [photo]).filter((p) => p.video).length}
                      onDone={() => afterDelete(batchMode ? activeSelected : [photo.id])}
                    />
                  </div>
                ),
                faces: batchMode ? null : video ? (
                  <VideoFaces
                    key={photo.id}
                    photoId={photo.id}
                    video={video}
                    onLook={() => {
                      touched();
                      return qc.invalidateQueries({queryKey: ['photos']});
                    }}
                  />
                ) : (
                  faces.panel
                ),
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
                    {photo.scan_id && (
                      <>
                        <p className="editor-subhint">
                          <small>{t('review.cropHint')}</small>
                        </p>
                        <Link className="btn" href={{pathname: '/split', query: {scan: photo.scan_id}}}>
                          {t('review.editSplit')}
                        </Link>
                      </>
                    )}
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
