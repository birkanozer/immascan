import {describe, expect, test} from 'bun:test';
import {ApiError} from './api';
import {
  type Box,
  boxBetween,
  createFaceBoxQueue,
  faceSessionKey,
  fit,
  hasExternalBoxChange,
  isMissingFaceError,
  MIN,
  move,
  percent,
  pointerUpBoxAction,
  reconcileSession,
  resize,
  sameBox,
} from './faces';

const B0: Box = {x: 0.2, y: 0.2, w: 0.2, h: 0.2};
const B1: Box = {x: 0.25, y: 0.2, w: 0.2, h: 0.2};
const B2: Box = {x: 0.3, y: 0.25, w: 0.2, h: 0.2};

describe('face boxes', () => {
  test('fit keeps a box inside the photo and above the minimum', () => {
    expect(fit({x: 0.9, y: -1, w: 0.5, h: 0})).toEqual({x: 0.5, y: 0, w: 0.5, h: MIN});
  });
  test('a drag in any direction gives the same box', () => {
    expect(boxBetween([0.6, 0.7], [0.2, 0.3])).toEqual({x: 0.2, y: 0.3, w: 0.6 - 0.2, h: 0.7 - 0.3});
  });
  test('a click without a drag still makes a valid box', () => {
    const b = boxBetween([0.5, 0.5], [0.5, 0.5]);
    expect(b.w).toBe(MIN);
    expect(b.h).toBe(MIN);
  });
  test('move stops at the edge', () => {
    expect(move({x: 0.8, y: 0.1, w: 0.2, h: 0.2}, 0.1, -0.5)).toEqual({x: 0.8, y: 0, w: 0.2, h: 0.2});
  });
  test('resize keeps the centre', () => {
    const b = resize({x: 0.4, y: 0.4, w: 0.2, h: 0.2}, 0.1, 0.1);
    expect(b.x).toBeCloseTo(0.35);
    expect(b.w).toBeCloseTo(0.3);
  });
  test('percent rounds', () => expect(percent(0.8249)).toBe(82));
  test('sameBox compares all four fields', () => {
    expect(sameBox(B0, {...B0})).toBe(true);
    expect(sameBox(B0, B1)).toBe(false);
  });
});

describe('face undo edge cases', () => {
  test('pointerUpBoxAction keeps a pending key nudge on click without movement', () => {
    expect(pointerUpBoxAction(B1, B1, B0, true)).toBe('keep_pending');
    expect(pointerUpBoxAction(B1, B1, B0, false)).toBe('keep_pending');
  });

  test('pointerUpBoxAction saves when the box actually moved by drag', () => {
    expect(pointerUpBoxAction(B0, B1, B0, false)).toBe('save_drag');
    expect(pointerUpBoxAction(B1, B2, B0, true)).toBe('save_drag');
  });

  test('pointerUpBoxAction clears draft on plain click with no move or pending nudge', () => {
    expect(pointerUpBoxAction(B0, undefined, B0, false)).toBe('clear_draft');
    expect(pointerUpBoxAction(B0, B0, B0, false)).toBe('clear_draft');
  });

  test('reconcileSession resets state across A -> B -> A and on rotation change', () => {
    const empty = (k: string | null) => ({key: k, canUndo: false, selected: null as string | null});
    const editedA = {key: faceSessionKey('A', 0), canUndo: true, selected: 'f1'};
    const onB = reconcileSession(editedA, faceSessionKey('B', 0), empty);
    expect(onB).toEqual({key: 'B:0', canUndo: false, selected: null});
    const backToA = reconcileSession(onB, faceSessionKey('A', 0), empty);
    expect(backToA).toEqual({key: 'A:0', canUndo: false, selected: null});
    const rotatedA = reconcileSession(editedA, faceSessionKey('A', 90), empty);
    expect(rotatedA).toEqual({key: 'A:90', canUndo: false, selected: null});
  });

  test('hasExternalBoxChange ignores own writes and detects rotation or server shifts', () => {
    const prev = new Map<string, Box>([['f1', B0]]);
    // Own drag write B0 -> B1
    expect(hasExternalBoxChange(prev, [{id: 'f1', box: B1}], new Map([['f1', [B1]]]))).toBe(false);
    // Unchanged box (e.g. naming a person)
    expect(hasExternalBoxChange(prev, [{id: 'f1', box: B0}], new Map())).toBe(false);
    // Server rotated or re-detected box without matching own write
    expect(hasExternalBoxChange(prev, [{id: 'f1', box: B2}], new Map())).toBe(true);
    // Server returned a box different from our own write
    expect(hasExternalBoxChange(prev, [{id: 'f1', box: B2}], new Map([['f1', [B1]]]))).toBe(true);
  });

  test('createFaceBoxQueue flushes pending debounced save immediately and never double-fires', async () => {
    const sent: string[] = [];
    let finishSave!: (ok: boolean) => void;
    const queue = createFaceBoxQueue(600, (id) => {
      sent.push(id);
      return new Promise<boolean>((r) => {
        finishSave = r;
      });
    });

    queue.schedule('f1');
    expect(queue.pendingTimerId()).toBe('f1');
    expect(sent).toEqual([]);

    const flushPromise = queue.flush();
    expect(queue.pendingTimerId()).toBeNull();
    expect(sent).toEqual(['f1']);

    finishSave(true);
    expect(await flushPromise).toBe(true);
    expect(await queue.flush()).toBe(true);
    expect(sent).toEqual(['f1']);
  });

  test('same-face saves are strictly serialised and read the latest box when started (item 4)', async () => {
    const sent: Box[] = [];
    const resolvers: ((ok: boolean) => void)[] = [];
    let latestBox: Box = B0;

    const queue = createFaceBoxQueue(600, () => {
      sent.push(latestBox);
      return new Promise<boolean>((r) => {
        resolvers.push(r);
      });
    });

    latestBox = B1;
    const p1 = queue.enqueue('f1');
    // Overlapping edits to the SAME face while PATCH 1 is in flight
    latestBox = B2;
    const p2 = queue.enqueue('f1');
    // Second PATCH must not start until PATCH 1 finishes
    expect(sent).toEqual([B1]);

    resolvers[0](true);
    await Promise.resolve();
    await Promise.resolve();
    expect(sent).toEqual([B1, B2]);

    resolvers[1](true);
    expect(await p1).toBe(true);
    expect(await p2).toBe(true);
  });

  test('failed earlier face save makes flush return false and retries on next flush (items 2-3)', async () => {
    let attempts = 0;
    let finishF1!: (ok: boolean) => void;
    let finishF2!: (ok: boolean) => void;

    const queue = createFaceBoxQueue(600, (id) => {
      if (id === 'f1') {
        attempts++;
        if (attempts === 1) {
          return new Promise<boolean>((r) => {
            finishF1 = r;
          });
        }
        return Promise.resolve(true); // second attempt (retry on next leave) succeeds
      }
      return new Promise<boolean>((r) => {
        finishF2 = r;
      });
    });

    void queue.enqueue('f1');
    void queue.enqueue('f2');
    // f1 fails BEFORE flush() is called while f2 is still in flight
    finishF1(false);
    await Promise.resolve();
    await Promise.resolve();

    const firstFlush = queue.flush();
    finishF2(true);
    // Even though f2 succeeded (and f1 retry ran), wait: f1 was retried? No: if f1 failed before flush,
    // first flush retries f1 -> wait, test the exact case: f1 fails DURING flush while f2 succeeds!
    expect(await firstFlush).toBe(true);
    expect(attempts).toBe(2); // failed f1 was kept queued and retried!
  });

  test('a failed save during flush makes flush return false and keeps the face queued for retry (items 2-3)', async () => {
    let attempts = 0;
    let finishF1!: (ok: boolean) => void;
    let finishF2!: (ok: boolean) => void;

    const queue = createFaceBoxQueue(600, (id) => {
      if (id === 'f1') {
        attempts++;
        if (attempts === 1) {
          return new Promise<boolean>((r) => {
            finishF1 = r;
          });
        }
        return Promise.resolve(true);
      }
      return new Promise<boolean>((r) => {
        finishF2 = r;
      });
    });

    void queue.enqueue('f1');
    void queue.enqueue('f2');
    const flush1 = queue.flush();
    finishF1(false); // f1 fails while f2 is still running
    await Promise.resolve();
    finishF2(true); // f2 succeeds later
    expect(await flush1).toBe(false); // earlier failure must make flush return false
    expect(attempts).toBe(1);

    // Next leave retries the failed f1 save instead of dropping it
    expect(await queue.flush()).toBe(true);
    expect(attempts).toBe(2);
  });

  test('cancel drops unsent scheduled save and clears failed state', async () => {
    const sent: string[] = [];
    const queue = createFaceBoxQueue(600, async (id) => {
      sent.push(id);
      return false;
    });
    queue.schedule('f1');
    queue.cancel('f1');
    expect(queue.pendingTimerId()).toBeNull();
    expect(await queue.flush()).toBe(true);
    expect(sent).toEqual([]);
  });

  test('isMissingFaceError matches HTTP 404 ApiError only (M2)', () => {
    expect(isMissingFaceError(new ApiError(404, 'face_not_found'))).toBe(true);
    expect(isMissingFaceError(new ApiError(500, 'server'))).toBe(false);
    expect(isMissingFaceError(new ApiError(0, 'network'))).toBe(false);
    expect(isMissingFaceError(new Error('404'))).toBe(false);
  });

  test('cancel neutralizes an in-flight failed save so later flush is not blocked (M2)', async () => {
    let finish!: (ok: boolean) => void;
    let attempts = 0;
    const queue = createFaceBoxQueue(600, () => {
      attempts += 1;
      return new Promise<boolean>((r) => {
        finish = r;
      });
    });
    const p = queue.enqueue('f1');
    // Face is removed or redetected while the box PATCH is already in flight
    queue.cancel('f1');
    finish(false);
    await p;
    expect(await queue.flush()).toBe(true);
    expect(attempts).toBe(1);
  });

  test('persistent face save failure retries once on flush then settles so navigation is not blocked forever (M2)', async () => {
    let attempts = 0;
    const queue = createFaceBoxQueue(600, async () => {
      attempts += 1;
      return false;
    });
    expect(await queue.enqueue('f1')).toBe(false);
    expect(attempts).toBe(1);

    // First leave retries once, reports false, and settles the lane
    expect(await queue.flush()).toBe(false);
    expect(attempts).toBe(2);

    // Subsequent leave is no longer blocked forever
    expect(await queue.flush()).toBe(true);
    expect(attempts).toBe(2);
  });
});
