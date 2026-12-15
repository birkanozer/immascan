import {describe, expect, test} from 'bun:test';
import {createWriteQueue, syncServerSeeds} from './write-queue';

const later = <T>(v: T, ms = 5) => new Promise<T>((r) => setTimeout(() => r(v), ms));

describe('createWriteQueue', () => {
  test('A → B → A sends all three in order, so the server ends on A', async () => {
    const q = createWriteQueue();
    q.seed('date', 'A');
    const sent: string[] = [];
    const send = (v: string, ms: number) => () => later(true, ms).then((ok) => (sent.push(v), ok));
    expect(q.offer('date', 'B', send('B', 20))).toBe(true);
    expect(q.offer('date', 'A', send('A', 1))).toBe(true); // differs from the last queued (B)
    await q.idle();
    expect(sent).toEqual(['B', 'A']);
    expect(q.failed()).toBe(false);
  });

  test('a value equal to the last queued one is not written again', async () => {
    const q = createWriteQueue();
    q.seed('description', 'x');
    expect(q.offer('description', 'x', () => later(true))).toBe(false);
    expect(q.offer('place', {lat: 1, lon: 2}, () => later(true))).toBe(true); // unseeded: always writes
    expect(q.offer('place', {lat: 1, lon: 2}, () => later(true))).toBe(false);
  });

  test('a failed write is retried by the next offer of the same value, and failed() reports it', async () => {
    const q = createWriteQueue();
    q.seed('date', 'A');
    q.offer('date', 'B', () => later(false));
    await q.idle();
    expect(q.failed()).toBe(true);
    expect(q.failedFields()).toEqual(['date']);
    expect(q.offer('date', 'B', () => later(true))).toBe(true);
    await q.idle();
    expect(q.failed()).toBe(false);
  });

  test('a rejected write counts as failed', async () => {
    const q = createWriteQueue();
    q.offer('date', 'B', () => Promise.reject(new Error('net')));
    await q.idle();
    expect(q.failed()).toBe(true);
  });

  test('Undo runs in FIFO order and makes the next offer of its fields always write', async () => {
    const q = createWriteQueue();
    q.seed('place', 'P1');
    const order: string[] = [];
    q.offer('place', 'P2', () => later(true, 10).then((ok) => (order.push('pick'), ok)));
    q.push(['place'], () => later(true, 1).then((ok) => (order.push('undo'), ok)));
    expect(q.offer('place', 'P2', () => later(true).then((ok) => (order.push('pick again'), ok)))).toBe(true);
    await q.idle();
    expect(order).toEqual(['pick', 'undo', 'pick again']);
  });

  test('idle() also waits for writes queued while it waits', async () => {
    const q = createWriteQueue();
    const done: string[] = [];
    q.offer('a', 1, () => later(true, 5).then((ok) => {
      q.offer('b', 1, () => later(true, 5).then((ok2) => (done.push('b'), ok2)));
      done.push('a');
      return ok;
    }));
    await q.idle();
    expect(done).toEqual(['a', 'b']);
  });

  test('reseed updates stale seed from fresh server value so typing the old seed writes (M1)', async () => {
    const q = createWriteQueue();
    q.seed('date', '1980');
    // AlbumMove changes server date from 1980 to 1990 while the same photo stays open
    expect(q.reseed('date', '1990')).toBe(true);
    const sent: string[] = [];
    expect(q.offer('date', '1980', () => later(true).then((ok) => (sent.push('1980'), ok)))).toBe(true);
    await q.idle();
    expect(sent).toEqual(['1980']);
  });

  test('reseed skips fields with an in-flight write so queued order is not clobbered (M1)', async () => {
    const q = createWriteQueue();
    q.seed('date', '1980');
    let releaseFirst!: (ok: boolean) => void;
    const sent: string[] = [];
    q.offer('date', '1990', () => new Promise<boolean>((r) => {
      releaseFirst = (ok) => (sent.push('1990'), r(ok));
    }));
    q.offer('date', '1980', () => later(true).then((ok) => (sent.push('1980'), ok)));
    // Intermediate server update while writes are still pending must not overwrite last='1980'
    expect(q.reseed('date', '1990')).toBe(false);
    await Promise.resolve();
    releaseFirst(true);
    await q.idle();
    expect(sent).toEqual(['1990', '1980']);
    // Once idle, reseed updates normally
    expect(q.reseed('date', '1995')).toBe(true);
    expect(q.offer('date', '1980', () => later(true).then((ok) => (sent.push('1980-again'), ok)))).toBe(true);
    await q.idle();
    expect(sent).toEqual(['1990', '1980', '1980-again']);
  });

  test('syncServerSeeds re-seeds only fields whose server value changed (M1)', async () => {
    const q = createWriteQueue();
    const placeA = {name: 'Bursa', lat: 40.18, lon: 29.06, place_id: null};
    const placeB = {name: 'İzmir', lat: 38.42, lon: 27.14, place_id: null};
    q.seed('date', '1980');
    q.seed('place', placeA);
    q.seed('description', 'hi');

    syncServerSeeds(
      q,
      {date: '1980', place: placeA, description: 'hi'},
      {date: '1990', place: placeB, description: 'hi'},
    );

    expect(q.offer('date', '1980', () => later(true))).toBe(true);
    expect(q.offer('place', placeA, () => later(true))).toBe(true);
    expect(q.offer('description', 'hi', () => later(true))).toBe(false);
    await q.idle();
  });

  test('retryFailed retries a failed place pick and succeeds once the error clears (M2)', async () => {
    const q = createWriteQueue();
    let attempts = 0;
    q.offer('place', {name: 'Bursa', lat: 40, lon: 29, place_id: null}, async () => {
      attempts += 1;
      return attempts > 1;
    });
    await q.idle();
    expect(q.failed()).toBe(true);
    expect(q.failedFields()).toEqual(['place']);

    expect(await q.retryFailed()).toBe(true);
    expect(attempts).toBe(2);
    expect(q.failed()).toBe(false);
  });

  test('retryFailed settles a persistent failure so navigation is never blocked forever (M2)', async () => {
    const q = createWriteQueue();
    const place = {name: 'Deleted fav', lat: 40, lon: 29, place_id: 'gone'};
    let attempts = 0;
    q.offer('place', place, async () => {
      attempts += 1;
      return false;
    });
    await q.idle();
    expect(q.failed()).toBe(true);

    // First leave retries once, reports false, and settles the unrecoverable write
    expect(await q.retryFailed()).toBe(false);
    expect(attempts).toBe(2);
    expect(q.failed()).toBe(false);
    expect(q.failedFields()).toEqual([]);

    // Next leave is no longer blocked
    expect(await q.retryFailed()).toBe(true);
    expect(attempts).toBe(2);

    // Offering the same place later still writes because settling unseeded it
    expect(q.offer('place', place, () => later(true))).toBe(true);
    await q.idle();
    expect(q.failed()).toBe(false);
  });

  test('retryFailed retries and settles a failed Undo push (M2)', async () => {
    const q = createWriteQueue();
    let attempts = 0;
    q.push(['date'], async () => {
      attempts += 1;
      return false;
    });
    await q.idle();
    expect(q.failed()).toBe(true);
    expect(q.failedFields()).toEqual(['date']);

    expect(await q.retryFailed()).toBe(false);
    expect(attempts).toBe(2);
    expect(q.failed()).toBe(false);
    expect(await q.retryFailed()).toBe(true);
  });

  test('a new offer supersedes a failed write so retryFailed does not double-run it (M2)', async () => {
    const q = createWriteQueue();
    let failedRuns = 0;
    let newRuns = 0;
    q.offer('date', '1980', async () => {
      failedRuns += 1;
      return false;
    });
    await q.idle();
    expect(q.failed()).toBe(true);

    q.offer('date', '1980', async () => {
      newRuns += 1;
      return true;
    });
    expect(await q.retryFailed()).toBe(true);
    await q.idle();
    expect(failedRuns).toBe(1);
    expect(newRuns).toBe(1);
    expect(q.failed()).toBe(false);
  });
});
