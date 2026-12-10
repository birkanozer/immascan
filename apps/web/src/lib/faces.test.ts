import {describe, expect, test} from 'bun:test';
import {boxBetween, fit, MIN, move, percent, resize} from './faces';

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
});
