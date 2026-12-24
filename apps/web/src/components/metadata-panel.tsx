'use client';
import {useFormatter, useLocale, useTranslations} from 'next-intl';
import {useEffect, useId, useMemo, useRef, useState} from 'react';
import {Err} from '@/components/err';
import {parseDate, previewDate} from '@/lib/dates';
import {errorCode} from '@/lib/errors';
import {dismissPrinted, patchPhotosMeta, type PhotoMeta, type PhotoPlace} from '@/lib/meta';
import {originalOffer, shownTime} from '@/lib/original';
import {printedOffer} from '@/lib/printed';
import {revertPatches, snapshot} from '@/lib/undo-meta';
import {createWriteQueue, syncServerSeeds, type WriteQueue} from '@/lib/write-queue';
import {useBeforeLeave} from './editor-tabs';
import {PlacePicker, type PlacePickerHandle} from './place-picker';

type FieldName = 'date' | 'place' | 'description';
type Draft = {ids: string[]; value: string};
type Snap = ReturnType<typeof snapshot>;
type UndoState = {
  fields: FieldName[]; // written together; the button stands at the first
  snap: Snap;
  noticeVisible: boolean;
  token: number;
};

const NOTICE_FADE_MS = 10_000;

function photoSeedValues(p: PhotoMeta): Record<FieldName, unknown> {
  return {
    date: (p.date.text ?? p.date.from ?? '').trim(),
    description: p.description ?? '',
    place: p.place ?? null,
  };
}

function createSeededQueue(photos: PhotoMeta[]): WriteQueue {
  const q = createWriteQueue();
  if (photos.length === 1) {
    const vals = photoSeedValues(photos[0]);
    q.seed('date', vals.date);
    q.seed('description', vals.description);
    q.seed('place', vals.place);
  }
  return q;
}

/**
 * Date, place and description of one photo, or of several at once (batch: every field starts
 * empty and only non-empty fields the user writes are applied). Every write (date, description,
 * place, Undo) goes through one FIFO write queue per panel so the latest value always wins and
 * `beforeLeave` awaits all pending writes, keeping failed drafts to retry on the next leave.
 */
export function MetadataPanel({
  photos,
  mapVisible = true,
  onSaved,
}: {
  photos: PhotoMeta[];
  mapVisible?: boolean;
  onSaved?: (m: PhotoMeta[]) => void;
}) {
  const t = useTranslations('meta');
  const locale = useLocale() as 'en' | 'tr';
  const format = useFormatter();
  const batch = photos.length > 1;
  const first = batch ? undefined : photos[0];
  const photoIds = useMemo(() => photos.map((p) => p.id), [photos]);
  const selectionKey = photoIds.join(',');

  const [dateDraft, setDateDraft] = useState<Draft | null>(null);
  const [descDraft, setDescDraft] = useState<Draft | null>(null);
  // In batch mode, fields start empty; after a batch write, display what was just applied until Undo/reset
  const [batchApplied, setBatchApplied] = useState<{
    date?: string;
    place?: PhotoPlace | null;
    description?: string;
  }>({});
  const [dismissed, setDismissed] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Partial<Record<FieldName, string>>>({});
  const [undoState, setUndoState] = useState<UndoState | null>(null);
  const [undoPending, setUndoPending] = useState(false);
  const [undoResetSeq, setUndoResetSeq] = useState(0);
  const [announcement, setAnnouncement] = useState<{text: string; seq: number}>({text: '', seq: 0});

  const dateId = useId();
  const previewId = useId();
  const descId = useId();

  const dateInputRef = useRef<HTMLInputElement>(null);
  const placeRef = useRef<PlacePickerHandle>(null);
  const mountedRef = useRef(true);
  const photosRef = useRef(photos);
  const selectionKeyRef = useRef(selectionKey);
  const dateDraftRef = useRef<Draft | null>(null);
  const descDraftRef = useRef<Draft | null>(null);
  const writeQueue = useRef<WriteQueue>(createWriteQueue());
  const queueSelectionRef = useRef<string | null>(null);
  const serverSeedsRef = useRef<{key: string; values: Record<FieldName, unknown>} | null>(null);
  const undoTokenRef = useRef(0);
  const queuedUndoTokenRef = useRef<number | null>(null);
  const fadeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    photosRef.current = photos;
    selectionKeyRef.current = selectionKey;
  }, [photos, selectionKey]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (fadeTimerRef.current) {
        clearTimeout(fadeTimerRef.current);
        fadeTimerRef.current = null;
      }
    };
  }, []);

  // Reset form and Undo state when switching photo or selection (keeps one map instance mounted)
  const [prevSelectionKey, setPrevSelectionKey] = useState(selectionKey);
  if (prevSelectionKey !== selectionKey) {
    setPrevSelectionKey(selectionKey);
    setDateDraft(null);
    setDescDraft(null);
    setBatchApplied({});
    setDismissed(false);
    setFieldErrors({});
    setUndoState(null);
    setUndoPending(false);
  }
  useEffect(() => {
    if (queueSelectionRef.current !== selectionKey) {
      queueSelectionRef.current = selectionKey;
      dateDraftRef.current = null;
      descDraftRef.current = null;
      queuedUndoTokenRef.current = null;
      if (fadeTimerRef.current) {
        clearTimeout(fadeTimerRef.current);
        fadeTimerRef.current = null;
      }
      writeQueue.current = createSeededQueue(photos);
      serverSeedsRef.current = photos.length === 1 ? {key: selectionKey, values: photoSeedValues(photos[0])} : null;
      return;
    }
    if (photos.length === 1) {
      const next = photoSeedValues(photos[0]);
      const prev = serverSeedsRef.current;
      if (prev && prev.key === selectionKey) {
        syncServerSeeds(writeQueue.current, prev.values, next);
      }
      serverSeedsRef.current = {key: selectionKey, values: next};
    } else {
      serverSeedsRef.current = null;
    }
  }, [photos, selectionKey]);

  function announce(text: string) {
    if (!mountedRef.current) return;
    setAnnouncement((prev) => ({text, seq: prev.seq + 1}));
  }

  function scheduleUndo(fields: FieldName[], snap: Snap, forSelection: string) {
    if (!mountedRef.current || selectionKeyRef.current !== forSelection) return;
    if (fadeTimerRef.current) clearTimeout(fadeTimerRef.current);
    const token = ++undoTokenRef.current;
    queuedUndoTokenRef.current = null;
    setUndoState({fields, snap, noticeVisible: true, token});
    announce(t('savedAnnounce', {field: format.list(fields.map((f) => t(f)))}));
    fadeTimerRef.current = setTimeout(() => {
      fadeTimerRef.current = null;
      if (!mountedRef.current) return;
      setUndoState((cur) => (cur && cur.token === token ? {...cur, noticeVisible: false} : cur));
    }, NOTICE_FADE_MS);
  }

  function clearError(field: FieldName) {
    setFieldErrors((prev) => (prev[field] ? {...prev, [field]: undefined} : prev));
  }

  /** 'original' (Apply or Dismiss of what a disc photo's file says) can change the date and the place. */
  async function saveField(what: FieldName | 'original', targetIds: string[], patch: Parameters<typeof patchPhotosMeta>[1], forSelection: string): Promise<boolean> {
    const fields: FieldName[] = what === 'original' ? ['date', 'place'] : [what];
    const [field] = fields; // an error shows here
    const idSet = new Set(targetIds);
    const snap = snapshot(photosRef.current.filter((p) => idSet.has(p.id)), what);
    clearError(field);
    try {
      const saved = await patchPhotosMeta(targetIds, patch);
      scheduleUndo(fields, snap, forSelection);
      const byId = new Map(saved.map((m) => [m.id, m]));
      photosRef.current = photosRef.current.map((p) => ({...p, ...byId.get(p.id)})); // the next queued write may start before a render
      onSaved?.(saved);
      return true;
    } catch (err) {
      if (mountedRef.current && selectionKeyRef.current === forSelection) {
        setFieldErrors((prev) => ({...prev, [field]: errorCode(err)}));
      }
      return false;
    }
  }

  function offerDate(focusOnInvalid: boolean): boolean {
    const draft = dateDraftRef.current;
    if (!draft) return true;
    const trimmed = draft.value.trim();
    if (batch && trimmed === '') {
      dateDraftRef.current = null;
      setDateDraft(null);
      return true;
    }
    const parsed = parseDate(draft.value);
    if (!parsed) {
      if (focusOnInvalid) dateInputRef.current?.focus();
      return false;
    }
    const ids = [...draft.ids];
    const forSelection = selectionKeyRef.current;
    const q = writeQueue.current;
    const clearIfUnchanged = () => {
      if (mountedRef.current && selectionKeyRef.current === forSelection && dateDraftRef.current === draft) {
        dateDraftRef.current = null;
        setDateDraft(null);
      }
    };
    const queued = q.offer('date', trimmed, async () => {
      const ok = await saveField('date', ids, {date: parsed}, forSelection);
      if (ok && mountedRef.current && selectionKeyRef.current === forSelection) {
        if (batch) setBatchApplied((prev) => ({...prev, date: trimmed}));
        clearIfUnchanged();
      }
      return ok;
    });
    if (!queued) {
      void q.idle().then(() => {
        if (!q.failedFields().includes('date')) clearIfUnchanged();
      });
    }
    return true;
  }

  function offerDescription() {
    const draft = descDraftRef.current;
    if (!draft) return;
    if (batch && draft.value.trim() === '') {
      descDraftRef.current = null;
      setDescDraft(null);
      return;
    }
    const ids = [...draft.ids];
    const valueSent = draft.value;
    const forSelection = selectionKeyRef.current;
    const q = writeQueue.current;
    const clearIfUnchanged = () => {
      if (mountedRef.current && selectionKeyRef.current === forSelection && descDraftRef.current === draft) {
        descDraftRef.current = null;
        setDescDraft(null);
      }
    };
    const queued = q.offer('description', valueSent, async () => {
      const ok = await saveField('description', ids, {description: valueSent}, forSelection);
      if (ok && mountedRef.current && selectionKeyRef.current === forSelection) {
        if (batch) setBatchApplied((prev) => ({...prev, description: valueSent}));
        clearIfUnchanged();
      }
      return ok;
    });
    if (!queued) {
      void q.idle().then(() => {
        if (!q.failedFields().includes('description')) clearIfUnchanged();
      });
    }
  }

  function handlePlacePick(nextPlace: PhotoPlace | null, targetIds?: string[], onSuccess?: () => void) {
    const ids = targetIds ? [...targetIds] : [...photoIds];
    const forSelection = selectionKeyRef.current;
    const q = writeQueue.current;
    const queued = q.offer('place', nextPlace, async () => {
      const ok = await saveField('place', ids, {place: nextPlace}, forSelection);
      if (ok && mountedRef.current && selectionKeyRef.current === forSelection) {
        if (batch) setBatchApplied((prev) => ({...prev, place: nextPlace}));
        onSuccess?.();
      }
      return ok;
    });
    if (!queued && onSuccess) {
      void q.idle().then(() => {
        if (mountedRef.current && selectionKeyRef.current === forSelection && !q.failedFields().includes('place')) {
          onSuccess();
        }
      });
    }
  }

  function handleUndo() {
    if (!undoState || queuedUndoTokenRef.current === undoState.token) return;
    const {fields, snap, token} = undoState;
    const [field] = fields;
    const forSelection = selectionKeyRef.current;
    const draftAtClick = field === 'date' ? dateDraftRef.current : field === 'description' ? descDraftRef.current : null;
    queuedUndoTokenRef.current = token;
    setUndoPending(true);
    writeQueue.current.push(fields, async () => {
      queuedUndoTokenRef.current = token;
      if (mountedRef.current && selectionKeyRef.current === forSelection) setUndoPending(true);
      clearError(field);
      try {
        const updated: PhotoMeta[] = [];
        for (const {id, patch} of revertPatches(snap)) {
          updated.push(...(await patchPhotosMeta([id], patch)));
        }
        if (!mountedRef.current || selectionKeyRef.current !== forSelection) {
          onSaved?.(updated);
          return true;
        }
        if (fadeTimerRef.current) {
          clearTimeout(fadeTimerRef.current);
          fadeTimerRef.current = null;
        }
        setUndoState(null);
        if (field === 'date' && dateDraftRef.current === draftAtClick) {
          dateDraftRef.current = null;
          setDateDraft(null);
        } else if (field === 'description' && descDraftRef.current === draftAtClick) {
          descDraftRef.current = null;
          setDescDraft(null);
        }
        setUndoResetSeq((n) => n + 1);
        if (batch) setBatchApplied((prev) => ({...prev, ...Object.fromEntries(fields.map((f) => [f, undefined]))}));
        announce(t('undoneAnnounce'));
        onSaved?.(updated);
        return true;
      } catch (err) {
        queuedUndoTokenRef.current = null;
        if (mountedRef.current && selectionKeyRef.current === forSelection) {
          setFieldErrors((prev) => ({...prev, [field]: errorCode(err)}));
        }
        return false;
      } finally {
        if (mountedRef.current) setUndoPending(false);
      }
    });
  }

  useBeforeLeave(async () => {
    const hadFailed = new Set(writeQueue.current.failedFields());
    const dateOk = offerDate(true);
    offerDescription();
    const placeOk = (await placeRef.current?.flush(dateOk)) ?? true;
    const retryOk = await writeQueue.current.retryFailed((f) => hadFailed.has(f));
    await writeQueue.current.idle();
    return dateOk && placeOk && retryOk && !writeQueue.current.failed();
  });

  const shownDate =
    dateDraft !== null ? dateDraft.value : batch ? (batchApplied.date ?? '') : (first?.date.text ?? first?.date.from ?? '');
  const parsed = dateDraft === null ? null : parseDate(dateDraft.value);
  const dateInvalid = dateDraft !== null && !(batch && dateDraft.value.trim() === '') && parsed === null;
  const shownDesc =
    descDraft !== null ? descDraft.value : batch ? (batchApplied.description ?? '') : (first?.description ?? '');
  const shownPlace = batch ? (batchApplied.place ?? null) : (first?.place ?? null);

  const offer = batch || !first ? null : printedOffer(first.printed, first.date);

  /** The printed date goes through the date field's own save (queue, Undo, album flag). */
  function applyPrinted() {
    if (!offer?.date?.text) return;
    const next = {ids: [...photoIds], value: offer.date.text};
    dateDraftRef.current = next;
    setDateDraft(next);
    offerDate(false);
  }

  async function dismissPrintedHint() {
    if (!first) return;
    clearError('date');
    try {
      onSaved?.([await dismissPrinted(first.id)]);
    } catch (err) {
      if (mountedRef.current) setFieldErrors((prev) => ({...prev, date: errorCode(err)}));
    }
  }

  // of a selection only the photos that have something to offer: Undo would rewrite the date of the others
  const offered = photos.filter((p) => originalOffer(p));
  const fromFile = first ? originalOffer(first) : null;

  /** Take over the date and place of the files the photos came as, or offer them no more. */
  function decideOriginal(original: 'apply' | 'dismiss') {
    const ids = offered.map((p) => p.id);
    const forSelection = selectionKeyRef.current;
    writeQueue.current.push(['date', 'place'], async () => {
      const ok = await saveField('original', ids, {original}, forSelection);
      if (ok && original === 'apply' && mountedRef.current && selectionKeyRef.current === forSelection) {
        dateDraftRef.current = null;
        setDateDraft(null);
        // the photos have dates of their own now: the field cannot show them all
        setBatchApplied((prev) => ({...prev, date: undefined, place: undefined}));
      }
      return ok;
    });
  }

  function renderUndo(field: FieldName) {
    if (!undoState || undoState.fields[0] !== field) return null;
    return (
      <span className="meta-undo">
        {undoState.noticeVisible && <span className="meta-saved-label">{t('saved')} · </span>}
        <button type="button" className="btn btn-sm" disabled={undoPending} onClick={handleUndo}>
          {t('undo')}
        </button>
      </span>
    );
  }

  return (
    <div className="meta-panel">
      <span className="sr-only" role="status" aria-live="polite">
        {announcement.text ? `${announcement.text}${announcement.seq % 2 === 1 ? '\u00A0' : ''}` : ''}
      </span>

      {batch && <p className="meta-batch-note">{t('batch', {count: photos.length})}</p>}
      {!batch && first?.date_missing && !dismissed && (
        <p className="chip" role="status">
          {t('noDate')}{' '}
          <button type="button" className="btn btn-sm" aria-label={t('dismiss')} onClick={() => setDismissed(true)}>
            ×
          </button>
        </p>
      )}

      {offer && (
        <div className="meta-printed" role="group" aria-label={t('printedTitle')}>
          {offer.date && (
            <p>
              <span>{t('printedDate', {line: offer.dateLine ?? '', date: previewDate(offer.date, locale)})}</span>
              <button type="button" className="btn btn-sm" disabled={undoPending} onClick={applyPrinted}>
                {t('printedApply')}
              </button>
            </p>
          )}
          {offer.places.length > 0 && (
            <p>
              <span>{t('printedText')}</span>
              {offer.places.map((line) => (
                <button
                  key={line}
                  type="button"
                  className="btn btn-sm"
                  aria-label={t('printedSearchPlace', {text: line})}
                  onClick={() => placeRef.current?.search(line)}
                >
                  {line}
                </button>
              ))}
            </p>
          )}
          <p>
            <button type="button" className="btn btn-sm" onClick={() => void dismissPrintedHint()}>
              {t('printedDismiss')}
            </button>
          </p>
        </div>
      )}

      {offered.length > 0 && (
        <div className="meta-printed" role="group" aria-label={t('originalTitle')}>
          {fromFile ? (
            <>
              {fromFile.at && (
                <p>
                  {[t(fromFile.source === 'camera' ? 'originalCamera' : 'originalFile', {date: shownTime(fromFile.at, locale)}), fromFile.camera].filter(Boolean).join(' · ')}
                </p>
              )}
              {fromFile.place && <p>{t('originalPlace', {lat: fromFile.place.lat.toFixed(4), lon: fromFile.place.lon.toFixed(4)})}</p>}
            </>
          ) : (
            <p>{t('originalBatch', {count: offered.length})}</p>
          )}
          {offered.some((p) => p.original?.doubtful) && <p>{t('originalDoubtful')}</p>}
          <p>
            <button type="button" className="btn btn-sm" disabled={undoPending} onClick={() => decideOriginal('apply')}>
              {batch ? t('originalApplyMany', {count: offered.length}) : t('originalApply')}
            </button>
            <button type="button" className="btn btn-sm" disabled={undoPending} onClick={() => decideOriginal('dismiss')}>
              {t('originalDismiss')}
            </button>
          </p>
        </div>
      )}

      <div className="meta-field">
        <div className="meta-field-head">
          <label htmlFor={dateId}>
            {t('date')}
            {first?.date_from_album && dateDraft === null && <small> ({t('fromAlbum')})</small>}
          </label>
          {renderUndo('date')}
        </div>
        <input
          ref={dateInputRef}
          id={dateId}
          value={shownDate}
          placeholder={t('datePlaceholder')}
          aria-invalid={dateInvalid || undefined}
          aria-describedby={previewId}
          onChange={(e) => {
            clearError('date');
            const prev = dateDraftRef.current;
            const next = {ids: prev ? prev.ids : [...photoIds], value: e.target.value};
            dateDraftRef.current = next;
            setDateDraft(next);
          }}
          onBlur={() => offerDate(false)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.ctrlKey && !e.metaKey && !e.altKey) {
              e.preventDefault();
              offerDate(false);
            }
          }}
        />
        <p id={previewId} className={dateInvalid ? 'meta-field-error' : 'meta-date-preview'} role={dateInvalid ? 'alert' : undefined}>
          {dateInvalid ? t('dateInvalid') : parsed ? previewDate(parsed, locale) : ''}
        </p>
        <Err error={fieldErrors.date} />
      </div>

      <PlacePicker
        ref={placeRef}
        value={shownPlace}
        targetIds={photoIds}
        selectionKey={selectionKey}
        undoResetSeq={undoResetSeq}
        mapVisible={mapVisible}
        onPick={handlePlacePick}
        disabled={undoPending}
        fromAlbum={!batch && Boolean(first?.place_from_album)}
        undoNotice={renderUndo('place')}
        error={fieldErrors.place ?? null}
      />

      <div className="meta-field">
        <div className="meta-field-head">
          <label htmlFor={descId}>{t('description')}</label>
          {renderUndo('description')}
        </div>
        <textarea
          id={descId}
          value={shownDesc}
          onChange={(e) => {
            clearError('description');
            const prev = descDraftRef.current;
            const next = {ids: prev ? prev.ids : [...photoIds], value: e.target.value};
            descDraftRef.current = next;
            setDescDraft(next);
          }}
          onBlur={offerDescription}
        />
        <Err error={fieldErrors.description} />
      </div>
    </div>
  );
}
