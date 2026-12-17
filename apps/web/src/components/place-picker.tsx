'use client';
import {useQueryClient} from '@tanstack/react-query';
import {useLocale, useTranslations} from 'next-intl';
import {type ReactNode, type Ref, useEffect, useId, useImperativeHandle, useMemo, useRef, useState} from 'react';
import {Link} from '@/i18n/navigation';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {
  type Candidate,
  fetchNearestPlace,
  geocodeQuery,
  type Job,
  useApi,
  useFavourites,
  useGeoConfig,
  useGeocode,
  useJob,
} from '@/lib/geo';
import {useTileConfig} from '@/lib/maps';
import type {PhotoPlace} from '@/lib/meta';
import {mapPlaceName} from '@/lib/place-name';
import {placeEnterAction} from '@/lib/place-search';
import {parseCoordPair, runStarSave} from '@/lib/undo-meta';
import {type MapMarker, MapView} from './map-view';

type IndexedCandidate = Candidate & {key: string};

export type PlacePickerHandle = {
  flush: (focusOnInvalid: boolean) => Promise<boolean>;
  /** Type `text` into the place search and focus it (a printed place name, m30). */
  search: (text: string) => void;
};

function candidateKey(c: Candidate, idx: number): string {
  return `${c.source}:${c.source_ref ?? c.place_id ?? ''}:${c.lat.toFixed(5)}:${c.lon.toFixed(5)}:${idx}`;
}

/**
 * Integrated place picker: search combobox + ARIA listbox (favourites first, offline packs,
 * explicit "Search online" button) + MapView showing results as markers. Clicking the map
 * looks up the nearest known place; dragging the pin or editing lat/lon stays the keyboard route.
 * Keeps one MapView instance across photo switches and mounts it only while `mapVisible` is true.
 */
export function PlacePicker({
  ref,
  value,
  targetIds,
  selectionKey,
  undoResetSeq,
  mapVisible,
  onPick,
  disabled = false,
  fromAlbum = false,
  undoNotice,
  error,
}: {
  ref?: Ref<PlacePickerHandle>;
  value: PhotoPlace | null;
  targetIds: string[];
  selectionKey: string;
  undoResetSeq: number;
  mapVisible: boolean;
  onPick: (place: PhotoPlace | null, ids?: string[], onSuccess?: () => void) => void;
  disabled?: boolean;
  fromAlbum?: boolean;
  undoNotice?: ReactNode;
  error?: string | null;
}) {
  const t = useTranslations('meta');
  const te = useTranslations();
  const locale = useLocale();
  const qc = useQueryClient();

  const inputId = useId();
  const listboxId = useId();
  const latId = useId();
  const lonId = useId();
  const coordErrId = useId();

  const [typed, setTyped] = useState('');
  const [q, setQ] = useState('');
  const [onlineFor, setOnlineFor] = useState<string | null>(null);
  const [activeIndex, setActiveIndex] = useState(-1);
  const [origin, setOrigin] = useState<Pick<Candidate, 'source' | 'source_ref'> | null>(null);
  const [nearestFromNominatim, setNearestFromNominatim] = useState(false);
  const [lookingUp, setLookingUp] = useState(false);
  const [offerPack, setOfferPack] = useState<string | null>(null);
  const [packJobId, setPackJobId] = useState<string | null>(null);
  const [noticeDismissed, setNoticeDismissed] = useState(false);

  // Lat/lon keyboard inputs: kept as strings while editing and until PATCH succeeds
  const [coordDraft, setCoordDraft] = useState<{lat: string; lon: string; targetIds: string[]} | null>(null);
  const [coordError, setCoordError] = useState(false);
  const latRef = useRef<HTMLInputElement>(null);
  const lonRef = useRef<HTMLInputElement>(null);
  const listboxRef = useRef<HTMLUListElement>(null);
  const coordDraftRef = useRef<{lat: string; lon: string; targetIds: string[]} | null>(null);
  const lookupRef = useRef<Promise<void> | null>(null);
  const starRef = useRef<Promise<boolean> | null>(null);
  const placeSeq = useRef(0);
  const enterSeq = useRef(0);
  const valueRef = useRef(value);
  const targetIdsRef = useRef(targetIds);

  useEffect(() => {
    valueRef.current = value;
    targetIdsRef.current = targetIds;
  }, [value, targetIds]);

  // Reset per-selection state without remounting MapView
  const [prevSelectionKey, setPrevSelectionKey] = useState(selectionKey);
  if (prevSelectionKey !== selectionKey) {
    setPrevSelectionKey(selectionKey);
    setTyped('');
    setQ('');
    setOnlineFor(null);
    setActiveIndex(-1);
    setOrigin(null);
    setNearestFromNominatim(false);
    setLookingUp(false);
    setOfferPack(null);
    setPackJobId(null);
    setCoordDraft(null);
    setCoordError(false);
  }
  useEffect(() => {
    coordDraftRef.current = null;
    placeSeq.current += 1;
    enterSeq.current += 1;
  }, [selectionKey]);

  // Undo clears any stale coordinate draft/error
  const [prevUndoResetSeq, setPrevUndoResetSeq] = useState(undoResetSeq);
  if (prevUndoResetSeq !== undoResetSeq) {
    setPrevUndoResetSeq(undoResetSeq);
    setCoordDraft(null);
    setCoordError(false);
  }
  useEffect(() => {
    coordDraftRef.current = null;
    placeSeq.current += 1;
    enterSeq.current += 1;
  }, [undoResetSeq]);

  useEffect(() => {
    const h = setTimeout(() => setQ(typed.trim()), 250);
    return () => clearTimeout(h);
  }, [typed]);

  const nominatim = useGeoConfig().data?.nominatim_enabled === true;
  const tileOnline = useTileConfig().data?.online === true;
  const found = useGeocode(q, onlineFor === q);
  const favs = useFavourites();

  const star = useApi(
    (p: PhotoPlace) =>
      api<{id: string}>('/places', 'POST', {
        name: p.name,
        lat: p.lat,
        lon: p.lon,
        ...(origin?.source === 'geonames' || origin?.source === 'nominatim' ? origin : {}),
      }),
    'places',
  );

  const packJob = useJob(packJobId);
  const packRunning = packJob.data !== undefined && ['queued', 'running'].includes(packJob.data.status);
  const packStatus = packJob.data?.status;
  useEffect(() => {
    if (packStatus === 'done') void qc.invalidateQueries({queryKey: ['packs']});
  }, [packStatus, qc]);

  const startPack = useApi(
    (pack: string) =>
      api<Job>(`/geo/packs/${pack}`, 'POST').then((j) => {
        setPackJobId(j.id);
        return j;
      }),
    'packs',
  );

  const {reset: resetStar} = star;
  const {reset: resetStartPack} = startPack;
  useEffect(() => {
    resetStar();
    resetStartPack();
  }, [selectionKey, resetStar, resetStartPack]);

  // Build candidate list: search results when typing (>=2 chars), or top favourites before typing
  const results: IndexedCandidate[] = useMemo(() => {
    if (q.length >= 2) {
      return (found.data?.items ?? []).map((c, idx) => ({...c, key: candidateKey(c, idx)}));
    }
    const filter = typed.trim().toLowerCase();
    return (favs.data?.items ?? [])
      .filter((f) => !filter || f.name.toLowerCase().includes(filter))
      .slice(0, 5)
      .map(
        (f, idx): IndexedCandidate => ({
          name: f.name,
          lat: f.lat,
          lon: f.lon,
          source: 'favourite',
          source_ref: f.source_ref,
          place_id: f.id,
          key: `favourite:${f.id}:${idx}`,
        }),
      );
  }, [q, found.data?.items, favs.data?.items, typed]);

  const safeActive = activeIndex >= 0 && activeIndex < results.length ? activeIndex : -1;
  const activeOptionId = safeActive >= 0 ? `${listboxId}-opt-${safeActive}` : undefined;
  const activeMarkerId = safeActive >= 0 ? results[safeActive].key : null;

  // Scroll only the listbox container when arrow keys move the active option (never the page)
  useEffect(() => {
    if (safeActive < 0) return;
    const list = listboxRef.current;
    const opt = list?.children[safeActive] as HTMLElement | undefined;
    if (!list || !opt) return;
    const top = opt.offsetTop;
    const bottom = top + opt.offsetHeight;
    if (top < list.scrollTop) list.scrollTop = top;
    else if (bottom > list.scrollTop + list.clientHeight) list.scrollTop = bottom - list.clientHeight;
  }, [safeActive, results.length]);

  const mapMarkers: MapMarker[] = useMemo(
    () =>
      results.map((c) => ({
        id: c.key,
        name: c.name,
        lat: c.lat,
        lon: c.lon,
        favourite: c.source === 'favourite',
      })),
    [results],
  );

  function bumpPlaceSeq() {
    placeSeq.current += 1;
    setLookingUp(false);
  }

  function pickCandidate(c: IndexedCandidate) {
    bumpPlaceSeq();
    enterSeq.current += 1;
    setOrigin({source: c.source, source_ref: c.source_ref});
    setNearestFromNominatim(c.source === 'nominatim');
    setOfferPack(null);
    setPackJobId(null);
    setTyped('');
    setQ('');
    setOnlineFor(null);
    setActiveIndex(-1);
    coordDraftRef.current = null;
    setCoordDraft(null);
    setCoordError(false);
    onPick({name: c.name, lat: c.lat, lon: c.lon, place_id: c.place_id}, targetIdsRef.current);
  }

  function handleMarkerPick(markerId: string) {
    const hit = results.find((r) => r.key === markerId);
    if (hit) pickCandidate(hit);
  }

  function handleMapClick(pt: {lat: number; lon: number}) {
    const seq = ++placeSeq.current;
    const capturedIds = [...targetIdsRef.current];
    setLookingUp(true);
    coordDraftRef.current = null;
    setCoordDraft(null);
    setCoordError(false);
    const p = (async () => {
      try {
        const res = await fetchNearestPlace(pt.lat, pt.lon, nominatim);
        if (seq !== placeSeq.current) return;
        if (res.offer_pack !== offerPack) {
          setOfferPack(res.offer_pack);
          setPackJobId(null);
        }
        if (res.item) {
          setOrigin({source: res.item.source, source_ref: res.item.source_ref});
          setNearestFromNominatim(res.source === 'nominatim');
          onPick({name: res.item.name, lat: pt.lat, lon: pt.lon, place_id: null}, capturedIds);
          return;
        }
        setOrigin(null);
        setNearestFromNominatim(false);
        onPick({name: mapPlaceName(undefined, pt.lat, pt.lon), lat: pt.lat, lon: pt.lon, place_id: null}, capturedIds);
      } catch {
        if (seq !== placeSeq.current) return;
        setOrigin(null);
        setNearestFromNominatim(false);
        onPick({name: mapPlaceName(undefined, pt.lat, pt.lon), lat: pt.lat, lon: pt.lon, place_id: null}, capturedIds);
      } finally {
        if (seq === placeSeq.current) setLookingUp(false);
      }
    })().finally(() => {
      if (lookupRef.current === p) lookupRef.current = null;
    });
    lookupRef.current = p;
  }

  function handlePinDrag(pt: {lat: number; lon: number}) {
    bumpPlaceSeq();
    setOrigin(null);
    setNearestFromNominatim(false);
    coordDraftRef.current = null;
    setCoordDraft(null);
    setCoordError(false);
    const cur = valueRef.current;
    onPick({name: mapPlaceName(cur?.name, pt.lat, pt.lon), lat: pt.lat, lon: pt.lon, place_id: null}, targetIdsRef.current);
  }

  function commitCoords(focusOnInvalid = false): boolean {
    const draft = coordDraftRef.current;
    if (!draft) return true;
    const parsed = parseCoordPair(draft.lat, draft.lon);
    if (parsed.kind === 'empty') {
      coordDraftRef.current = null;
      setCoordDraft(null);
      setCoordError(false);
      return true;
    }
    if (parsed.kind === 'invalid') {
      setCoordError(true);
      if (focusOnInvalid) (parsed.field === 'lat' ? latRef.current : lonRef.current)?.focus();
      return false;
    }
    bumpPlaceSeq();
    setCoordError(false);
    setOrigin(null);
    setNearestFromNominatim(false);
    const cur = valueRef.current;
    const nextPlace: PhotoPlace = {
      name: mapPlaceName(cur?.name, parsed.lat, parsed.lon),
      lat: parsed.lat,
      lon: parsed.lon,
      place_id: null,
    };
    onPick(nextPlace, draft.targetIds, () => {
      if (coordDraftRef.current === draft) {
        coordDraftRef.current = null;
        setCoordDraft(null);
      }
    });
    return true;
  }

  useImperativeHandle(ref, () => ({
    async flush(focusOnInvalid: boolean) {
      while (lookupRef.current) await lookupRef.current;
      const starOk = starRef.current ? await starRef.current : true;
      return commitCoords(focusOnInvalid) && starOk;
    },
    search(text: string) {
      enterSeq.current += 1;
      setTyped(text);
      setActiveIndex(-1);
      document.getElementById(inputId)?.focus();
    },
  }));

  const searchOnline = () => {
    const trimmed = typed.trim();
    if (trimmed.length < 2) return;
    enterSeq.current += 1;
    setQ(trimmed);
    setOnlineFor(trimmed);
    setActiveIndex(-1);
  };

  const countryName = useMemo(() => {
    if (!offerPack) return '';
    try {
      return new Intl.DisplayNames(locale, {type: 'region'}).of(offerPack) ?? offerPack;
    } catch {
      return offerPack;
    }
  }, [offerPack, locale]);

  const showMapNotice =
    mapVisible &&
    tileOnline &&
    !noticeDismissed &&
    typeof window !== 'undefined' &&
    window.localStorage.getItem('immascan.mapNoticeSeen') === null;

  const showOsmCredit = nearestFromNominatim || Boolean(found.data?.items.some((c) => c.source === 'nominatim'));
  const shownLat = coordDraft ? coordDraft.lat : value ? String(Number(value.lat.toFixed(5))) : '';
  const shownLon = coordDraft ? coordDraft.lon : value ? String(Number(value.lon.toFixed(5))) : '';

  return (
    <div className="place-picker">
      <div className="meta-field-head">
        <label htmlFor={inputId}>
          {t('place')}
          {fromAlbum && <small> ({t('fromAlbum')})</small>}
        </label>
        {undoNotice}
      </div>

      {value && (
        <div className="place-current" role="group" aria-label={t('currentPlace')}>
          <span className="place-current-text">
            <strong>{value.name}</strong>{' '}
            <small>
              {value.lat.toFixed(4)}, {value.lon.toFixed(4)}
            </small>
          </span>
          <span className="place-current-actions">
            {!value.place_id && (
              <button
                type="button"
                className="btn btn-sm"
                aria-label={t('favourite')}
                disabled={disabled || star.isPending}
                onClick={() => {
                  if (starRef.current) return;
                  bumpPlaceSeq();
                  const p = runStarSave({
                    place: value,
                    targetIds: targetIdsRef.current,
                    createFavourite: (pl) => star.mutateAsync(pl),
                    onPick: (fav, ids) => onPick(fav, ids),
                  }).finally(() => {
                    if (starRef.current === p) starRef.current = null;
                  });
                  starRef.current = p;
                }}
              >
                ★
              </button>
            )}
            <button
              type="button"
              className="btn btn-sm"
              aria-label={t('clearPlace')}
              disabled={disabled}
              onClick={() => {
                bumpPlaceSeq();
                setOrigin(null);
                setNearestFromNominatim(false);
                coordDraftRef.current = null;
                setCoordDraft(null);
                setCoordError(false);
                onPick(null, targetIdsRef.current);
              }}
            >
              ×
            </button>
          </span>
        </div>
      )}
      {star.isError && <p role="alert" className="meta-field-error">{te(errorKey(errorCode(star.error)))}</p>}
      {error && <p role="alert" className="meta-field-error">{te(errorKey(error))}</p>}

      <div className="place-search-row">
        <input
          id={inputId}
          type="search"
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={results.length > 0}
          aria-controls={results.length > 0 ? listboxId : undefined}
          aria-activedescendant={activeOptionId}
          value={typed}
          placeholder={t('placePlaceholder')}
          disabled={disabled}
          onChange={(e) => {
            enterSeq.current += 1;
            setTyped(e.target.value);
            setActiveIndex(-1);
          }}
          onKeyDown={(e) => {
            if (e.key === 'ArrowDown') {
              if (results.length === 0) return;
              e.preventDefault();
              e.stopPropagation();
              setActiveIndex((prev) => (prev + 1) % results.length);
            } else if (e.key === 'ArrowUp') {
              if (results.length === 0) return;
              e.preventDefault();
              e.stopPropagation();
              setActiveIndex((prev) => (prev <= 0 ? results.length - 1 : prev - 1));
            } else if (e.key === 'Enter' && !e.ctrlKey && !e.metaKey && !e.altKey) {
              e.preventDefault();
              const action = placeEnterAction({
                typed,
                query: q,
                activeIndex: safeActive,
                resultCount: results.length,
                resultsReady: q.length >= 2 && found.isSuccess,
                nominatim,
                onlineFor,
              });
              if (action.kind === 'pick' && results[action.index]) {
                pickCandidate(results[action.index]);
              } else if (action.kind === 'flush') {
                setQ(action.query);
                setActiveIndex(-1);
                const seq = ++enterSeq.current;
                if (action.query.length >= 2) {
                  void qc
                    .fetchQuery(geocodeQuery(action.query, onlineFor === action.query))
                    .then((data) => {
                      if (seq !== enterSeq.current || data.items.length === 0) return;
                      pickCandidate({...data.items[0], key: candidateKey(data.items[0], 0)});
                    })
                    .catch(() => {});
                }
              } else if (action.kind === 'searchOnline') {
                searchOnline();
              }
            } else if (e.key === 'Escape') {
              if (safeActive >= 0 || typed) {
                e.preventDefault();
                e.stopPropagation();
                enterSeq.current += 1;
                setActiveIndex(-1);
                setTyped('');
                setQ('');
                setOnlineFor(null);
              }
            }
          }}
        />
        {nominatim && (
          <button
            type="button"
            className="btn btn-sm"
            disabled={disabled || typed.trim().length < 2}
            onClick={searchOnline}
          >
            {t('searchOnline')}
          </button>
        )}
      </div>

      {results.length > 0 && (
        <ul ref={listboxRef} id={listboxId} role="listbox" aria-label={t('placeResults')} className="place-results">
          {results.map((c, idx) => {
            const isActive = idx === safeActive;
            return (
              <li
                key={c.key}
                id={`${listboxId}-opt-${idx}`}
                role="option"
                aria-selected={isActive}
                className={isActive ? 'place-option is-active' : 'place-option'}
                onMouseEnter={() => setActiveIndex(idx)}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => pickCandidate(c)}
              >
                {c.source === 'favourite' && <span aria-hidden="true">★ </span>}
                <span>{c.name}</span>
              </li>
            );
          })}
        </ul>
      )}

      {q.length >= 2 && found.isSuccess && found.data.items.length === 0 && (
        <p className="place-hint">
          <small>{t('noPlaces')}</small>
        </p>
      )}
      {found.data?.failed.includes('nominatim') && (
        <p role="alert" className="meta-field-error">
          {t('nominatimFailed')}
        </p>
      )}

      {showMapNotice && (
        <p role="note" className="chip">
          {t('mapNotice')} <Link href="/settings/places#online">{t('mapNoticeSwitch')}</Link>{' '}
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              window.localStorage.setItem('immascan.mapNoticeSeen', '1');
              setNoticeDismissed(true);
            }}
          >
            {t('dismiss')}
          </button>
        </p>
      )}

      {mapVisible && (
        <div className="place-map-wrap" aria-busy={lookingUp || undefined}>
          <MapView
            pin={value}
            markers={mapMarkers}
            activeMarkerId={activeMarkerId}
            fitMarkers={q.length >= 2}
            onMapClick={handleMapClick}
            onPinDrag={handlePinDrag}
            onPick={handleMarkerPick}
            className="place-map"
          />
        </div>
      )}

      {offerPack && (
        <div className="place-offer chip" role="status">
          {packStatus === 'done' ? (
            <span>{t('packDownloaded', {country: countryName})}</span>
          ) : (
            <button
              type="button"
              className="btn btn-sm"
              disabled={startPack.isPending || packRunning}
              onClick={() => startPack.mutate(offerPack)}
            >
              {packRunning
                ? t('downloadingPack', {country: countryName})
                : t('downloadPack', {country: countryName})}
            </button>
          )}
          <button
            type="button"
            className="btn btn-sm"
            aria-label={t('dismiss')}
            onClick={() => {
              setOfferPack(null);
              setPackJobId(null);
            }}
          >
            ×
          </button>
        </div>
      )}
      {(packStatus === 'failed' || startPack.isError) && (
        <p role="alert" className="meta-field-error">
          {startPack.isError ? te(errorKey(errorCode(startPack.error))) : t('packFailed')}
        </p>
      )}

      <div
        className="place-coords"
        onBlur={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
            commitCoords(false);
          }
        }}
      >
        <label htmlFor={latId}>
          <span>{t('latitude')}</span>
          <input
            ref={latRef}
            id={latId}
            type="number"
            step="any"
            min={-90}
            max={90}
            value={shownLat}
            disabled={disabled}
            aria-invalid={coordError || undefined}
            aria-describedby={coordError ? coordErrId : undefined}
            onChange={(e) => {
              setCoordError(false);
              const prev = coordDraftRef.current;
              const next = {
                lat: e.target.value,
                lon: prev ? prev.lon : shownLon,
                targetIds: prev ? prev.targetIds : [...targetIdsRef.current],
              };
              coordDraftRef.current = next;
              setCoordDraft(next);
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.ctrlKey && !e.metaKey && !e.altKey) {
                e.preventDefault();
                commitCoords(false);
              }
            }}
          />
        </label>
        <label htmlFor={lonId}>
          <span>{t('longitude')}</span>
          <input
            ref={lonRef}
            id={lonId}
            type="number"
            step="any"
            min={-180}
            max={180}
            value={shownLon}
            disabled={disabled}
            aria-invalid={coordError || undefined}
            aria-describedby={coordError ? coordErrId : undefined}
            onChange={(e) => {
              setCoordError(false);
              const prev = coordDraftRef.current;
              const next = {
                lat: prev ? prev.lat : shownLat,
                lon: e.target.value,
                targetIds: prev ? prev.targetIds : [...targetIdsRef.current],
              };
              coordDraftRef.current = next;
              setCoordDraft(next);
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.ctrlKey && !e.metaKey && !e.altKey) {
                e.preventDefault();
                commitCoords(false);
              }
            }}
          />
        </label>
      </div>
      {coordError && (
        <p id={coordErrId} role="alert" className="meta-field-error">
          {t('coordsInvalid')}
        </p>
      )}
      {showOsmCredit && (
        <p className="place-credit">
          <small>{t('osmCredit')}</small>
        </p>
      )}
    </div>
  );
}
