import {expect, test} from 'bun:test';
import {decidedBy, formatMs, type OrientationState} from './orientation';

const base: OrientationState = {choice: 'auto', active: 'v1', env: null, v2_ready: true, benchmark: null, job_id: null, failed: false};
const bench = {v1: {ms: 8.2, correct: 10}, v2: {ms: 363.2, correct: 10}, total: 10, measured_at: '2026-12-17T20:00:00Z', pick: 'v2' as const};

test('formatMs shows milliseconds, then seconds', () => {
  expect([formatMs(8.2), formatMs(363.5), formatMs(999.4), formatMs(1000), formatMs(1260)]).toEqual(['8 ms', '364 ms', '999 ms', '1.0 s', '1.3 s']);
});

test('decidedBy names what chose the model in use', () => {
  expect(decidedBy(base)).toBe('default');
  expect(decidedBy({...base, benchmark: bench, active: 'v2'})).toBe('benchmark');
  expect(decidedBy({...base, benchmark: bench, choice: 'v1'})).toBe('choice');
  expect(decidedBy({...base, benchmark: bench, choice: 'v1', env: 'v2', active: 'v2'})).toBe('env');
  // v2 asked for (by the benchmark, the choice or the variable) but its files are gone
  expect(decidedBy({...base, benchmark: bench, v2_ready: false})).toBe('missing');
  expect(decidedBy({...base, choice: 'v2', v2_ready: false})).toBe('missing');
  expect(decidedBy({...base, env: 'v2', v2_ready: false})).toBe('missing');
});
