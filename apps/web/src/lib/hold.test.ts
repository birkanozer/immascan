import {expect, test} from 'bun:test';
import {createHold, HOLD_MS} from './hold';

function fakeTimers() {
  let pending: {fn: () => void; ms: number} | null = null;
  return {
    timers: {set: (fn: () => void, ms: number) => (pending = {fn, ms}), clear: () => (pending = null)},
    fire: () => {
      const p = pending;
      pending = null;
      p?.fn();
      return p?.ms;
    },
  };
}

test('a short press is a tap and never peeks', () => {
  const log: string[] = [];
  const f = fakeTimers();
  const h = createHold(() => log.push('peek'), () => log.push('end'), f.timers);
  h.down();
  expect(h.up()).toBe('tap');
  expect(f.fire()).toBeUndefined(); // the timer was cleared
  expect(log).toEqual([]);
});

test('a long press peeks, and its release ends the peek without applying', () => {
  const log: string[] = [];
  const f = fakeTimers();
  const h = createHold(() => log.push('peek'), () => log.push('end'), f.timers);
  h.down();
  expect(f.fire()).toBe(HOLD_MS);
  expect(log).toEqual(['peek']);
  expect(h.up()).toBe('hold');
  expect(log).toEqual(['peek', 'end']);
  expect(h.up()).toBe('none'); // pointerleave after pointerup: nothing more
});

test('cancel during a peek ends it once; cancel before it starts does nothing', () => {
  const log: string[] = [];
  const f = fakeTimers();
  const h = createHold(() => log.push('peek'), () => log.push('end'), f.timers);
  h.down();
  h.cancel();
  expect(f.fire()).toBeUndefined();
  h.down();
  f.fire();
  h.cancel();
  h.cancel();
  expect(log).toEqual(['peek', 'end']);
});
