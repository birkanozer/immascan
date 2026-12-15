'use client';
import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useEffect, useRef, useState} from 'react';
import {useBeforeLeave} from '@/components/editor-tabs';
import {FacePanel} from '@/components/face-panel';
import {api} from '@/lib/api';
import {errorCode} from '@/lib/errors';
import {
  type Box,
  boxBetween,
  createFaceBoxQueue,
  type Face,
  type FaceBoxQueue,
  faceSessionKey,
  hasExternalBoxChange,
  isMissingFaceError,
  MIN,
  move,
  type Person,
  pointerUpBoxAction,
  reconcileSession,
  resize,
  sameBox,
  START,
  STEP,
} from '@/lib/faces';
import {createHistory} from '@/lib/history';

type Drag = {id: string; start: [number, number]; box: Box; stored: Box; hadPendingKeySave: boolean};
type BoxEdit = {id: string; box: Box};

const UNDO_LIMIT = 20;

function FaceLeaveGuard({onLeave}: {onLeave: () => Promise<boolean>}) {
  useBeforeLeave(onLeave);
  return null;
}

type FaceState = {
  key: string | null;
  selected: string | null;
  draw: boolean;
  sketch: Box | null;
  drafts: Record<string, Box>;
  canUndo: boolean;
  error: string | null;
};

const emptyState = (key: string | null): FaceState => ({
  key,
  selected: null,
  draw: false,
  sketch: null,
  drafts: {},
  canUndo: false,
  error: null,
});

/**
 * Shared state and UI for face boxes over the photo (`overlay`) and the naming panel inside
 * the Faces tab (`panel`). Shortcuts and box interaction are active only while `active` is true.
 * Pass the photo's current `rotation` so rotating clears pre-rotation undo entries.
 */
export function useFaceEditor(photoId: string | null, active: boolean, rotation = 0) {
  const t = useTranslations('faces');
  const qc = useQueryClient();
  const sessionKey = faceSessionKey(photoId, rotation);
  const faces = useQuery({
    queryKey: ['faces', photoId],
    queryFn: () => api<Face[]>(`/photos/${photoId}/faces`),
    enabled: !!photoId,
    refetchInterval: photoId && active ? 3000 : false, // a detection job may still be running
  });
  const people = useQuery({
    queryKey: ['people'],
    queryFn: () => api<Person[]>('/people'),
    enabled: !!photoId,
  });

  // Refetch faces when the Faces tab becomes active so background detection shows up at once
  useEffect(() => {
    if (active && photoId) void qc.invalidateQueries({queryKey: ['faces', photoId]});
  }, [active, photoId, qc]);

  const [raw, setRaw] = useState<FaceState>(() => emptyState(sessionKey));
  if (raw.key !== sessionKey) {
    setRaw(emptyState(sessionKey));
  }
  const state = reconcileSession(raw, sessionKey, emptyState);

  const currentSessionKey = useRef(sessionKey);
  useEffect(() => {
    currentSessionKey.current = sessionKey;
  }, [sessionKey]);
  const update = (patch: Partial<Omit<FaceState, 'key'>> | ((s: FaceState) => Partial<Omit<FaceState, 'key'>>)) => {
    if (currentSessionKey.current !== sessionKey) return; // ignore async results resolved after navigating away or rotating
    setRaw((prev) => {
      if (currentSessionKey.current !== sessionKey) return prev;
      const base = reconcileSession(prev, sessionKey, emptyState);
      return {...base, ...(typeof patch === 'function' ? patch(base) : patch)};
    });
  };

  const draw = active && state.draw;
  const svg = useRef<SVGSVGElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const drag = useRef<Drag | null>(null);
  const origin = useRef<[number, number] | null>(null);
  const keyOrigin = useRef<string | null>(null);
  const historyRef = useRef<{key: string | null; stack: ReturnType<typeof createHistory<BoxEdit>>}>({
    key: sessionKey,
    stack: createHistory<BoxEdit>(UNDO_LIMIT),
  });
  const draftsRef = useRef<{key: string | null; map: Record<string, Box>}>({key: sessionKey, map: {}});
  const knownBoxesRef = useRef<{key: string | null; map: Map<string, Box>}>({key: sessionKey, map: new Map()});
  const ownWritesRef = useRef<{key: string | null; map: Map<string, Box[]>}>({key: sessionKey, map: new Map()});
  const saveBoxRef = useRef<(id: string) => Promise<boolean>>(async () => true);
  const boxQueueRef = useRef<FaceBoxQueue | null>(null);
  const getBoxQueue = () => (boxQueueRef.current ??= createFaceBoxQueue(600, (id) => saveBoxRef.current(id)));
  const groups = useRef(new Map<string, SVGGElement>());
  const [focusId, setFocusId] = useState<string | null>(null);
  const list = faces.data ?? [];

  useEffect(() => {
    drag.current = null;
    origin.current = null;
    keyOrigin.current = null;
    boxQueueRef.current?.cancel();
    historyRef.current = {key: sessionKey, stack: createHistory<BoxEdit>(UNDO_LIMIT)};
    draftsRef.current = {key: sessionKey, map: {}};
    knownBoxesRef.current = {key: sessionKey, map: new Map()};
    ownWritesRef.current = {key: sessionKey, map: new Map()};
  }, [sessionKey]);

  // Clear undo history if server-returned face boxes changed outside our own edits (e.g. rotation or redetect)
  useEffect(() => {
    if (!faces.data || !sessionKey) return;
    if (knownBoxesRef.current.key !== sessionKey) {
      knownBoxesRef.current = {key: sessionKey, map: new Map()};
    }
    if (ownWritesRef.current.key !== sessionKey) {
      ownWritesRef.current = {key: sessionKey, map: new Map()};
    }
    const prev = knownBoxesRef.current.map;
    const expected = ownWritesRef.current.map;
    const external = prev.size > 0 && hasExternalBoxChange(prev, faces.data, expected);
    const nextKnown = new Map<string, Box>();
    for (const f of faces.data) {
      nextKnown.set(f.id, f.box);
      const writes = expected.get(f.id);
      if (writes) {
        const remaining = writes.filter((b) => !sameBox(b, f.box));
        if (remaining.length > 0) expected.set(f.id, remaining);
        else expected.delete(f.id);
      }
    }
    knownBoxesRef.current = {key: sessionKey, map: nextKnown};
    if (external) {
      if (historyRef.current.key === sessionKey) historyRef.current.stack.clear();
      ownWritesRef.current = {key: sessionKey, map: new Map()};
      setRaw((s) => (s.key === sessionKey && s.canUndo ? {...s, canUndo: false} : s));
    }
  }, [faces.data, sessionKey]);

  useEffect(() => {
    if (active && focusId && groups.current.get(focusId)) {
      groups.current.get(focusId)?.focus();
      setFocusId(null);
    }
  }, [active, focusId, faces.data]);

  async function act<T>(work: () => Promise<T>): Promise<T | undefined> {
    if (!photoId) return;
    update({error: null});
    try {
      const out = await work();
      await Promise.all([qc.invalidateQueries({queryKey: ['faces', photoId]}), qc.invalidateQueries({queryKey: ['people']})]);
      return out;
    } catch (err) {
      update({error: errorCode(err)});
      await qc.invalidateQueries({queryKey: ['faces', photoId]});
    }
  }
  const getHistory = () => {
    if (historyRef.current.key !== sessionKey) {
      historyRef.current = {key: sessionKey, stack: createHistory<BoxEdit>(UNDO_LIMIT)};
    }
    return historyRef.current.stack;
  };
  const clearHistory = () => {
    getHistory().clear();
    ownWritesRef.current = {key: sessionKey, map: new Map()};
    update({canUndo: false});
  };
  const pushUndo = (id: string, box: Box) => {
    const h = getHistory();
    h.push({id, box});
    update({canUndo: h.canUndo()});
  };
  const recordOwnWrite = (id: string, box: Box) => {
    if (ownWritesRef.current.key !== sessionKey) {
      ownWritesRef.current = {key: sessionKey, map: new Map()};
    }
    const listForId = ownWritesRef.current.map.get(id) ?? [];
    listForId.push(box);
    ownWritesRef.current.map.set(id, listForId);
  };
  const currentDrafts = () => (draftsRef.current.key === sessionKey ? draftsRef.current.map : {});
  const setDraft = (id: string, box: Box | null) => {
    if (currentSessionKey.current !== sessionKey) return;
    const next = {...currentDrafts()};
    if (box) next[id] = box;
    else delete next[id];
    draftsRef.current = {key: sessionKey, map: next};
    update({drafts: next});
  };
  async function saveBox(id: string): Promise<boolean> {
    if (keyOrigin.current === id) keyOrigin.current = null;
    if (currentSessionKey.current !== sessionKey || !photoId) return true;
    const box = currentDrafts()[id];
    if (!box) return true;
    recordOwnWrite(id, box);
    update({error: null});
    try {
      await api(`/faces/${id}`, 'PATCH', {box});
      await Promise.all([qc.invalidateQueries({queryKey: ['faces', photoId]}), qc.invalidateQueries({queryKey: ['people']})]);
      if (currentDrafts()[id] === box) setDraft(id, null);
      return true;
    } catch (err) {
      if (isMissingFaceError(err)) {
        setDraft(id, null);
        await qc.invalidateQueries({queryKey: ['faces', photoId]});
        return true;
      }
      update({error: errorCode(err)});
      await qc.invalidateQueries({queryKey: ['faces', photoId]});
      return false;
    }
  }
  useEffect(() => {
    saveBoxRef.current = saveBox;
  });
  const flushPending = () => {
    keyOrigin.current = null;
    return boxQueueRef.current ? boxQueueRef.current.flush() : Promise.resolve(true);
  };
  async function undoBox() {
    if (!photoId) return;
    const h = getHistory();
    let entry = h.undo();
    while (entry && !list.some((f) => f.id === entry!.id)) {
      entry = h.undo();
    }
    update({canUndo: h.canUndo()});
    if (!entry) return;

    const wasUnsentDraft = keyOrigin.current === entry.id || boxQueueRef.current?.pendingTimerId() === entry.id;
    if (wasUnsentDraft) {
      boxQueueRef.current?.cancel(entry.id);
      keyOrigin.current = null;
    }
    const cur = list.find((f) => f.id === entry.id);
    if (wasUnsentDraft && cur && sameBox(cur.box, entry.box)) {
      setDraft(entry.id, null);
      return;
    }
    setDraft(entry.id, entry.box);
    await getBoxQueue().enqueue(entry.id);
  }
  async function addFace(box: Box = START) {
    if (!photoId) return;
    const face = await act(() => api<Face>(`/photos/${photoId}/faces`, 'POST', {box}));
    if (face && currentSessionKey.current === sessionKey) {
      update({selected: face.id});
      setFocusId(face.id); // keyboard users land on the new box and can move it right away
    }
  }
  async function deleteFace(id: string) {
    if (keyOrigin.current === id) keyOrigin.current = null;
    boxQueueRef.current?.cancel(id);
    setDraft(id, null);
    await act(() => api(`/faces/${id}`, 'DELETE'));
    update((s) => (s.selected === id ? {selected: null} : {}));
  }
  async function redetect() {
    if (!photoId) return;
    keyOrigin.current = null;
    boxQueueRef.current?.cancel();
    draftsRef.current = {key: sessionKey, map: {}};
    update({drafts: {}});
    clearHistory();
    await act(() => api(`/photos/${photoId}/faces/detect`, 'POST'));
  }

  useEffect(() => {
    if (!active || !photoId) return;
    const onKey = (e: KeyboardEvent) => {
      const el = e.target instanceof Element ? e.target : null;
      if (el && (el.matches('input, textarea, select') || (el instanceof HTMLElement && el.isContentEditable))) return;
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && (e.key === 'z' || e.key === 'Z')) {
        const panel = panelRef.current;
        const tabPanel = el?.closest('[role="tabpanel"]');
        const inFaces = Boolean(
          el &&
            ((panel && (panel.contains(el) || (tabPanel && tabPanel.contains(panel)))) ||
              el.closest('.editor-photo') ||
              (el.getAttribute('role') === 'tab' && el.getAttribute('aria-selected') === 'true')),
        );
        if (!inFaces) return;
        e.preventDefault();
        if (getHistory().canUndo()) void undoBox();
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey || e.repeat) return; // browser find, key repeat: no face data
      if (e.key === 'f' || e.key === 'F') addFace();
      else if (e.key === 'Escape') update({draw: false});
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });
  useEffect(() => {
    return () => boxQueueRef.current?.cancel();
  }, []);

  const point = (e: React.PointerEvent): [number, number] => {
    const r = svg.current!.getBoundingClientRect();
    return [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height];
  };
  function onKeyBox(e: React.KeyboardEvent, f: Face) {
    const arrows: Record<string, [number, number]> = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};
    const box = currentDrafts()[f.id] ?? f.box;
    if (e.key in arrows) {
      const [dx, dy] = arrows[e.key];
      const next = e.shiftKey ? resize(box, dx * STEP, dy * STEP) : move(box, dx * STEP, dy * STEP);
      if (!sameBox(next, box)) {
        if (keyOrigin.current && keyOrigin.current !== f.id) {
          const prevId = keyOrigin.current;
          keyOrigin.current = null;
          void getBoxQueue().enqueue(prevId);
        }
        if (keyOrigin.current !== f.id) {
          pushUndo(f.id, box);
          keyOrigin.current = f.id;
        }
        setDraft(f.id, next);
        getBoxQueue().schedule(f.id); // one save (and re-embed) after the key presses stop
      }
    } else if (e.key === 'Delete' || e.key === 'Backspace') {
      void deleteFace(f.id);
    } else if (e.key === 'Enter' || e.key === ' ') update({selected: f.id});
    else return;
    e.preventDefault();
    e.stopPropagation(); // the Review screen's arrow keys browse photos
  }

  const nameOf = (f: Face) => people.data?.find((p) => p.id === (f.person_id ?? f.auto_person_id))?.name;
  const isAuto = (f: Face) => !f.person_id && !!f.auto_person_id;
  const label = (f: Face, i: number) => {
    const name = nameOf(f);
    if (name && isAuto(f)) return t('faceAuto', {n: i + 1, name});
    return name ? t('faceNamed', {n: i + 1, name}) : t('faceUnnamed', {n: i + 1});
  };

  const overlay =
    photoId && active ? (
      <div className="face-layer">
        <svg
          ref={svg}
          viewBox="0 0 1 1"
          preserveAspectRatio="none"
          className={draw ? 'drawing' : undefined}
          onPointerDown={(e) => {
            if (!draw) return;
            e.stopPropagation(); // drawing a box, not panning the zoomed photo
            (e.target as Element).setPointerCapture(e.pointerId);
            origin.current = point(e);
          }}
          onPointerMove={(e) => {
            if (origin.current) update({sketch: boxBetween(origin.current, point(e))});
            else if (drag.current) {
              const d = drag.current;
              const p = point(e);
              setDraft(d.id, move(d.box, p[0] - d.start[0], p[1] - d.start[1]));
            }
          }}
          onPointerUp={() => {
            if (origin.current) {
              const box = state.sketch;
              origin.current = null;
              update({sketch: null, draw: false});
              if (box && box.w > MIN && box.h > MIN) addFace(box);
            } else if (drag.current) {
              const {id, box: prevBox, stored, hadPendingKeySave} = drag.current;
              drag.current = null;
              const nextBox = currentDrafts()[id];
              const action = pointerUpBoxAction(prevBox, nextBox, stored, hadPendingKeySave);
              if (action === 'save_drag') {
                pushUndo(id, prevBox);
                void getBoxQueue().enqueue(id);
              } else if (action === 'clear_draft') {
                setDraft(id, null);
              }
            }
          }}
          onPointerCancel={() => {
            if (origin.current) {
              origin.current = null;
              update({sketch: null, draw: false});
            } else if (drag.current) {
              const {id, box: prevBox, stored, hadPendingKeySave} = drag.current;
              drag.current = null;
              if (hadPendingKeySave || !sameBox(prevBox, stored)) setDraft(id, prevBox);
              else setDraft(id, null);
            }
          }}
        >
          {list.map((f, i) => {
            const b = state.drafts[f.id] ?? f.box;
            return (
              <g
                key={f.id}
                ref={(el) => {
                  if (el) groups.current.set(f.id, el);
                  else groups.current.delete(f.id);
                }}
                role="button"
                tabIndex={0}
                aria-pressed={state.selected === f.id}
                aria-label={label(f, i)}
                onClick={() => update({selected: f.id})}
                onKeyDown={(e) => onKeyBox(e, f)}
                onPointerDown={(e) => {
                  if (draw) return;
                  e.stopPropagation();
                  (e.target as Element).setPointerCapture(e.pointerId);
                  update({selected: f.id});
                  const pendingId = boxQueueRef.current?.pendingTimerId() ?? null;
                  const hadPendingKeySave = pendingId === f.id || keyOrigin.current === f.id;
                  if (pendingId !== null) {
                    keyOrigin.current = null;
                    void getBoxQueue().enqueue(pendingId);
                  }
                  drag.current = {id: f.id, start: point(e), box: currentDrafts()[f.id] ?? f.box, stored: f.box, hadPendingKeySave};
                }}
              >
                <rect className={f.person_id ? 'face-box named' : isAuto(f) ? 'face-box auto' : 'face-box'} x={b.x} y={b.y} width={b.w} height={b.h} />
              </g>
            );
          })}
          {state.sketch && <rect className="face-box" x={state.sketch.x} y={state.sketch.y} width={state.sketch.w} height={state.sketch.h} />}
        </svg>
        {list.map((f, i) => {
          const b = state.drafts[f.id] ?? f.box;
          const name = nameOf(f);
          return (
            <span key={f.id} className="face-tag" style={{left: `${b.x * 100}%`, top: `${(b.y + b.h) * 100}%`}} aria-hidden="true">
              {name ?? i + 1}
              {f.confirmed && f.person_id ? ' ✓' : ''}
              {name && isAuto(f) ? ` · ${t('auto')}` : ''}
            </span>
          );
        })}
      </div>
    ) : null;

  const panel = photoId ? (
    <div ref={panelRef}>
      <FaceLeaveGuard onLeave={flushPending} />
      <FacePanel
        key={photoId}
        faces={list}
        people={people.data ?? []}
        selected={state.selected}
        onSelect={(id) => {
          update({selected: id});
          if (id) setFocusId(id);
        }}
        label={label}
        error={state.error}
        draw={draw}
        onDraw={() => update((s) => ({draw: !s.draw}))}
        onAdd={() => addFace()}
        onRedetect={() => void redetect()}
        onDelete={(id) => void deleteFace(id)}
        canUndo={state.canUndo}
        onUndo={() => void undoBox()}
        act={act}
      />
      <p className="editor-subhint">
        <small>{t('hint')}</small>
      </p>
    </div>
  ) : null;

  return {overlay, panel, flushPending};
}
