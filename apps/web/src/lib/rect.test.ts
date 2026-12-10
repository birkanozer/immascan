import {describe, expect, test} from 'bun:test';
import {angleTo, clamp, corners, normAngle, resizeCorner, type Rect} from './rect';

const r: Rect = {cx: 100, cy: 50, w: 40, h: 20, angle: 0};
const close = (a: number[], b: number[]) => a.forEach((v, i) => expect(v).toBeCloseTo(b[i], 6));

describe('rect maths', () => {
  test('corners of an upright box', () => {
    expect(corners(r)).toEqual([
      [80, 40],
      [120, 40],
      [120, 60],
      [80, 60],
    ]);
  });
  test('a clockwise angle turns the top-right corner down', () => {
    const [, tr] = corners({...r, angle: 90});
    close(tr, [110, 70]);
  });
  test('resizing keeps the opposite corner fixed, also when rotated', () => {
    for (const angle of [0, 30, -120]) {
      const box = {...r, angle};
      const before = corners(box)[0];
      const after = resizeCorner(box, 2, [300, 200]);
      // dragging past the opposite corner flips the box, so look the points up among all four
      const near = (p: number[]) => corners(after).some(([x, y]) => Math.hypot(x - p[0], y - p[1]) < 1e-6);
      expect(near(before)).toBe(true);
      expect(near([300, 200])).toBe(true);
    }
  });
  test('resizing never goes below the minimum side', () => {
    const tiny = resizeCorner(r, 2, [80, 40]);
    expect(tiny.w).toBe(8);
    expect(tiny.h).toBe(8);
  });
  test('rotate handle angle', () => {
    expect(angleTo(r, [100, 0])).toBeCloseTo(0);
    expect(angleTo(r, [200, 50])).toBeCloseTo(90);
    expect(angleTo(r, [0, 50])).toBeCloseTo(-90);
  });
  test('normAngle and clamp', () => {
    expect(normAngle(190)).toBe(-170);
    expect(normAngle(-540)).toBe(-180);
    expect(clamp({cx: -5, cy: 999, w: 2, h: 1e9, angle: 270}, 300, 400)).toEqual({
      cx: 0,
      cy: 400,
      w: 8,
      h: 500,
      angle: -90,
    });
  });
});
