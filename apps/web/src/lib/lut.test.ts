import {describe, expect, test} from 'bun:test';
import {applyLut} from './lut';

// a random 3x3x3 table and pixels; expected values from the numpy lookup of the API test
// (apps/api/tests/test_restore.py `trilinear`), so browser and server read the table alike
const table = Uint8Array.from([
  241, 160, 175, 229, 148, 198, 213, 57, 14, 76, 72, 223, 233, 1, 127, 210, 33, 204, 30, 119, 209, 77, 87, 71, 184, 65, 253, 113, 122, 129,
  149, 141, 130, 254, 206, 202, 179, 159, 87, 253, 119, 55, 216, 41, 219, 156, 29, 11, 113, 9, 36, 131, 248, 119, 206, 234, 210, 161, 112,
  131, 68, 127, 97, 63, 254, 3, 24, 49, 248, 177, 225, 51, 184, 94, 125, 0, 158, 212, 169, 39, 136,
]);
const px = [
  [0, 0, 0],
  [255, 255, 255],
  [128, 64, 200],
  [10, 250, 99],
  [127, 128, 129],
];
const full = [
  [241.0, 160.0, 175.0],
  [169.0, 39.0, 136.0],
  [219.944, 126.136, 159.414],
  [75.995, 85.384, 98.026],
  [251.94, 117.211, 57.129],
];
const blended = [
  [144.6, 96.0, 105.0],
  [203.4, 125.4, 183.6],
  [183.167, 101.281, 175.648],
  [49.597, 151.23, 98.416],
  [201.964, 121.527, 85.877],
];

function run(strength: number): Uint8ClampedArray {
  const src = Uint8ClampedArray.from(px.flatMap((p) => [...p, 200]));
  const out = new Uint8ClampedArray(src.length);
  applyLut(src, out, {n: 3, table}, strength);
  return out;
}

describe('applyLut', () => {
  test('matches the numpy lookup at full strength', () => {
    const out = run(1);
    px.forEach((_, i) => full[i].forEach((v, c) => expect(Math.abs(out[i * 4 + c] - v)).toBeLessThanOrEqual(0.5)));
  });
  test('blends with the input like the render', () => {
    const out = run(0.6);
    px.forEach((_, i) => blended[i].forEach((v, c) => expect(Math.abs(out[i * 4 + c] - v)).toBeLessThanOrEqual(0.5)));
  });
  test('strength 0 is the input, alpha is kept', () => {
    const out = run(0);
    expect(Array.from(out)).toEqual(px.flatMap((p) => [...p, 200]));
  });
});
