import {describe, expect, test} from 'bun:test';
import {sameRatio, sidesRatio} from './ratio';

describe('ratio', () => {
  test('rounding differences count as the same shape, a crop does not', () => {
    expect(sameRatio(1.5, 1.505)).toBe(true);
    expect(sameRatio(1.5, 1.5 * 0.97)).toBe(false);
    expect(sameRatio(0.75, 1.5)).toBe(false);
  });

  test('the side-by-side box is two cells of the taller photo', () => {
    expect(sidesRatio(0.75, 1.5)).toBe(1.5);
    expect(sidesRatio(1.5, 0.75)).toBe(1.5);
  });
});
