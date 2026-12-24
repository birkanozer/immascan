import {ApiError} from './api';

// Face boxes are normalised (0..1) on the oriented photo, like the API stores them.
export type Box = {x: number; y: number; w: number; h: number};
export type Stage = 'childhood' | 'youth' | 'adulthood' | 'unknown';
export const stages: Stage[] = ['childhood', 'youth', 'adulthood', 'unknown'];
/** `auto_person_id`: an automatic, unconfirmed tag (shown as "auto"; never a recognition sample). A person in a
 * video, null in a photo: `at_ms`, where they are first seen, and `seconds`, about how long they are on screen. */
export type Face = {id: string; box: Box; sample_id: string; person_id: string | null; stage: Stage; confirmed: boolean; auto_person_id: string | null; at_ms: number | null; seconds: number | null};
/** Runs a request about a face, shows its error and loads the faces again. */
export type FaceAct = <T>(work: () => Promise<T>) => Promise<T | undefined>;
export type Suggestion = {person_id: string; score: number; band: 'likely' | 'maybe'};
export type Person = {id: string; name: string; note: string | null; birth_year: number | null; birth_month: number | null; birth_day: number | null; samples: Record<Stage, number>};

export const MIN = 0.02; // the API refuses smaller boxes
export const START: Box = {x: 0.4, y: 0.4, w: 0.2, h: 0.2};
export const STEP = 0.01;

const clamp01 = (v: number, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, v));

/** Keep a box inside the photo and at least MIN wide and high. */
export function fit(b: Box): Box {
  const w = clamp01(b.w, MIN, 1);
  const h = clamp01(b.h, MIN, 1);
  return {x: clamp01(b.x, 0, 1 - w), y: clamp01(b.y, 0, 1 - h), w, h};
}

/** The box spanned by two corner points, in either drag direction. */
export const boxBetween = (a: [number, number], b: [number, number]): Box =>
  fit({x: Math.min(a[0], b[0]), y: Math.min(a[1], b[1]), w: Math.abs(a[0] - b[0]), h: Math.abs(a[1] - b[1])});

export const move = (b: Box, dx: number, dy: number): Box => fit({...b, x: b.x + dx, y: b.y + dy});

/** Grow or shrink around the centre, so the face stays under the box. */
export const resize = (b: Box, dw: number, dh: number): Box =>
  fit({x: b.x - dw / 2, y: b.y - dh / 2, w: b.w + dw, h: b.h + dh});

export const percent = (score: number) => Math.round(score * 100);

export const sameBox = (a: Box, b: Box) => a.x === b.x && a.y === b.y && a.w === b.w && a.h === b.h;

/** Session key for per-photo face editing state; changes on photo switch or rotation. */
export const faceSessionKey = (photoId: string | null, rotation: number): string | null =>
  photoId ? `${photoId}:${rotation}` : null;

/** Reset per-photo state whenever the session key changes (including A -> B -> A and rotation). */
export function reconcileSession<S extends {key: string | null}>(
  prev: S,
  nextKey: string | null,
  makeEmpty: (key: string | null) => S,
): S {
  return prev.key === nextKey ? prev : makeEmpty(nextKey);
}

/** Decide what pointer-up on a face box should do, preserving any pending debounced key nudge. */
export function pointerUpBoxAction(
  dragStartBox: Box,
  draftBox: Box | undefined,
  storedBox: Box,
  hadPendingKeySave: boolean,
): 'save_drag' | 'keep_pending' | 'clear_draft' {
  if (draftBox && !sameBox(draftBox, dragStartBox)) return 'save_drag';
  if (hadPendingKeySave || (draftBox && !sameBox(draftBox, storedBox))) return 'keep_pending';
  return 'clear_draft';
}

/**
 * True when server-returned face boxes differ from `prev` in a way not explained by our own
 * recorded writes in `expected` (e.g. server-side rotation or face re-detection).
 */
export function hasExternalBoxChange(
  prev: ReadonlyMap<string, Box>,
  next: readonly Pick<Face, 'id' | 'box'>[],
  expected: ReadonlyMap<string, readonly Box[]>,
): boolean {
  const nextMap = new Map(next.map((f) => [f.id, f.box]));
  for (const [id, oldBox] of prev) {
    const newBox = nextMap.get(id);
    if (!newBox || sameBox(oldBox, newBox)) continue;
    const exp = expected.get(id);
    if (!exp || !exp.some((b) => sameBox(b, newBox))) return true;
  }
  return false;
}

/** True when a face box save got a 404 because the face (or photo) no longer exists. */
export const isMissingFaceError = (err: unknown): boolean => err instanceof ApiError && err.status === 404;

export type FaceBoxQueue = {
  /** Schedule a debounced save for `id` after `delayMs` (used for arrow-key nudges). */
  schedule: (id: string) => void;
  /** Cancel any unsent timer and failed-retry state for `id` (or all ids when omitted). */
  cancel: (id?: string) => void;
  /** Enqueue a save on `id`'s serial lane (runs strictly after any in-flight PATCH for `id`;
   *  coalesces concurrent writes so `send(id)` reads the latest draft when it starts). */
  enqueue: (id: string) => Promise<boolean>;
  /** Flush any pending timer, retry previously failed lanes, and await every lane; returns
   *  `false` if any save in the flush failed. */
  flush: () => Promise<boolean>;
  /** The id currently waiting in a debounce timer, if any. */
  pendingTimerId: () => string | null;
};

/** One serial queue per face id for box PATCHes, with keyboard debounce and failure retention. */
export function createFaceBoxQueue(
  delayMs: number,
  send: (id: string) => Promise<boolean>,
): FaceBoxQueue {
  type Lane = {
    running: Promise<boolean> | null;
    dirty: boolean;
    failed: boolean;
    settleOnFailure: boolean;
    generation: number;
    spanOk: boolean;
    drainResolve: ((ok: boolean) => void) | null;
    drainPromise: Promise<boolean> | null;
  };
  const lanes = new Map<string, Lane>();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let timerId: string | null = null;

  const getLane = (id: string): Lane => {
    let lane = lanes.get(id);
    if (!lane) {
      lane = {
        running: null,
        dirty: false,
        failed: false,
        settleOnFailure: false,
        generation: 0,
        spanOk: true,
        drainResolve: null,
        drainPromise: null,
      };
      lanes.set(id, lane);
    }
    return lane;
  };

  function runLane(id: string, lane: Lane): void {
    const gen = lane.generation;
    const settle = lane.settleOnFailure;
    lane.dirty = false;
    lane.failed = false;
    lane.settleOnFailure = false;
    let raw: Promise<boolean>;
    try {
      raw = send(id);
    } catch {
      raw = Promise.resolve(false);
    }
    const p = raw
      .catch(() => false)
      .then((ok) => {
        const cancelled = lane.generation !== gen;
        if (!cancelled && !ok) {
          lane.spanOk = false;
          if (!settle) lane.failed = true;
        }
        if (lane.running === p) lane.running = null;
        if (lane.dirty) {
          runLane(id, lane);
        } else {
          const finalOk = lane.spanOk;
          lane.spanOk = true;
          const r = lane.drainResolve;
          lane.drainResolve = null;
          lane.drainPromise = null;
          if (!lane.failed) lanes.delete(id);
          r?.(finalOk);
        }
        return cancelled ? true : ok;
      });
    lane.running = p;
  }

  function enqueueInternal(id: string, settleOnFailure: boolean): Promise<boolean> {
    if (timerId === id) {
      clearTimeout(timer);
      timer = undefined;
      timerId = null;
    }
    const lane = getLane(id);
    lane.settleOnFailure = settleOnFailure;
    if (!lane.drainPromise) {
      lane.spanOk = true;
      lane.drainPromise = new Promise<boolean>((r) => {
        lane.drainResolve = r;
      });
    }
    if (lane.running) {
      lane.dirty = true;
    } else {
      runLane(id, lane);
    }
    return lane.drainPromise;
  }

  const enqueue = (id: string): Promise<boolean> => enqueueInternal(id, false);

  return {
    schedule(id) {
      clearTimeout(timer);
      timerId = id;
      timer = setTimeout(() => {
        timer = undefined;
        const target = timerId;
        timerId = null;
        if (target !== null) void enqueue(target);
      }, delayMs);
    },
    cancel(id) {
      if (id === undefined) {
        clearTimeout(timer);
        timer = undefined;
        timerId = null;
        for (const [laneId, lane] of [...lanes.entries()]) {
          lane.generation += 1;
          lane.dirty = false;
          lane.failed = false;
          lane.settleOnFailure = false;
          if (!lane.running) lanes.delete(laneId);
        }
        return;
      }
      if (timerId === id) {
        clearTimeout(timer);
        timer = undefined;
        timerId = null;
      }
      const lane = lanes.get(id);
      if (lane) {
        lane.generation += 1;
        lane.dirty = false;
        lane.failed = false;
        lane.settleOnFailure = false;
        if (!lane.running) lanes.delete(id);
      }
    },
    enqueue,
    async flush() {
      let ok = true;
      if (timerId !== null) {
        const target = timerId;
        clearTimeout(timer);
        timer = undefined;
        timerId = null;
        void enqueue(target);
      }
      for (const [id, lane] of [...lanes.entries()]) {
        if (lane.failed && !lane.running) {
          void enqueueInternal(id, true);
        }
      }
      while (true) {
        const active = [...lanes.values()]
          .map((l) => l.drainPromise)
          .filter((p): p is Promise<boolean> => p !== null);
        if (active.length === 0) break;
        const results = await Promise.all(active);
        if (!results.every(Boolean)) ok = false;
      }
      return ok;
    },
    pendingTimerId() {
      return timerId;
    },
  };
}
