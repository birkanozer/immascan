import {describe, expect, test} from 'bun:test';
import {createWriteQueue} from './write-queue';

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
});
