import {describe, expect, test} from 'bun:test';
import {diffRegions, NOISE_FLOOR} from './diffmap';

const W = 320;
const H = 160;

function grey(v = 120) {
  return new Uint8ClampedArray(W * H * 4).fill(v);
}
function paint(buf: Uint8ClampedArray, x0: number, y0: number, w: number, h: number, delta: number) {
  for (let y = y0; y < y0 + h; y++) for (let x = x0; x < x0 + w; x++) buf[(y * W + x) * 4] += delta;
}

describe('diffRegions', () => {
  test('identical buffers: nothing', () => {
    expect(diffRegions(grey(), grey(), W, H)).toEqual([]);
  });

  test('one changed block: one region around it', () => {
    const b = grey();
    paint(b, 200, 40, 50, 30, 40);
    const r = diffRegions(grey(), b, W, H);
    expect(r).toHaveLength(1);
    const cell = W / 32;
    expect(r[0].x).toBeLessThanOrEqual(200);
    expect(r[0].y).toBeLessThanOrEqual(40);
    expect(r[0].x).toBeGreaterThan(200 - cell);
    expect(r[0].y).toBeGreaterThan(40 - cell);
    expect(r[0].x + r[0].w).toBeGreaterThanOrEqual(250);
    expect(r[0].x + r[0].w).toBeLessThan(250 + cell);
    expect(r[0].y + r[0].h).toBeGreaterThanOrEqual(70);
    expect(r[0].y + r[0].h).toBeLessThan(70 + cell);
  });

  test('sub-threshold noise and lone pixels: nothing', () => {
    const b = grey();
    for (let i = 0; i < b.length; i += 4) b[i] += ((i * 7919) % (2 * NOISE_FLOOR - 1)) - (NOISE_FLOOR - 1); // -5..+5
    b[(80 * W + 160) * 4 + 1] = 255; // one hot pixel
    expect(diffRegions(grey(), b, W, H)).toEqual([]);
  });

  test('strongest first, at most two', () => {
    const b = grey();
    paint(b, 10, 10, 70, 50, 30); // medium
    paint(b, 200, 20, 80, 60, 30); // large
    paint(b, 20, 100, 70, 50, 30); // as strong as the medium one, but only two are kept
    expect(diffRegions(grey(), b, W, H)).toHaveLength(2);
    expect(diffRegions(grey(), b, W, H)[0].x).toBe(200);
  });

  test('a region under half of the strongest is left out', () => {
    const b = grey();
    paint(b, 150, 60, 80, 60, 30);
    paint(b, 280, 120, 20, 20, 30); // small
    expect(diffRegions(grey(), b, W, H, 5).map((r) => r.x)).toEqual([150]);
  });
});
