import {describe, expect, test} from 'bun:test';
import {clampView, FIT, keepInView, loupeLayout, MAX_SCALE, panBy, toPhoto, wheelFactor, zoomAt} from './zoom';

const W = 800;
const H = 600;

describe('zoomAt', () => {
  test('keeps the point under the pointer', () => {
    const v = zoomAt(FIT, 2, 200, 150, W, H);
    expect(v.scale).toBe(2);
    expect(toPhoto(v, 200, 150, W, H)).toEqual(toPhoto(FIT, 200, 150, W, H));
  });
  test('never below fit or above the maximum', () => {
    expect(zoomAt(FIT, 0.5, 10, 10, W, H)).toEqual(FIT);
    expect(zoomAt(FIT, 100, 10, 10, W, H).scale).toBe(MAX_SCALE);
  });
  test('zooming out to fit centres the photo again', () => {
    const v = zoomAt(zoomAt(FIT, 4, 700, 500, W, H), 0.1, 100, 100, W, H);
    expect(v).toEqual(FIT);
  });
});

describe('pan', () => {
  test('no empty edge shows', () => {
    const v = zoomAt(FIT, 2, 0, 0, W, H);
    expect(panBy(v, 500, 500, W, H)).toEqual({scale: 2, x: 0, y: 0});
    expect(panBy(v, -5000, -5000, W, H)).toEqual({scale: 2, x: -W, y: -H});
  });
  test('clampView fixes a stale view', () => expect(clampView({scale: 0.5, x: 9, y: 9}, W, H)).toEqual(FIT));
});

describe('keepInView', () => {
  test('a point off screen is brought in', () => {
    const v = zoomAt(FIT, 4, 0, 0, W, H); // the top left quarter of a quarter shows
    const moved = keepInView(v, 0.9, 0.9, W, H);
    const [px, py] = [moved.x + 0.9 * W * 4, moved.y + 0.9 * H * 4];
    expect(px).toBeLessThanOrEqual(0.9 * W + 1e-9);
    expect(py).toBeLessThanOrEqual(0.9 * H + 1e-9);
  });
  test('a visible point does not move the view', () => {
    const v = zoomAt(FIT, 2, 400, 300, W, H);
    expect(keepInView(v, 0.5, 0.5, W, H)).toEqual(v);
  });
});

test('wheel up zooms in, down zooms out', () => {
  expect(wheelFactor(-100)).toBeGreaterThan(1);
  expect(wheelFactor(100)).toBeLessThan(1);
  expect(wheelFactor(0)).toBe(1);
});

describe('loupeLayout', () => {
  const R = 80;
  test('the lens follows the photo point and the image centres on it', () => {
    const l = loupeLayout(FIT, [0.5, 0.5], W, H, R, 0, 4000, 3000);
    expect([l.left, l.top]).toEqual([400, 300]);
    expect([l.bgX, l.bgY]).toEqual([R - 2000, R - 1500]);
  });
  test('the lens stays inside the frame and the image covers the lens at the corners', () => {
    const a = loupeLayout(FIT, [0, 0], W, H, R, 0, 4000, 3000);
    expect([a.left, a.top, a.bgX, a.bgY]).toEqual([R, R, 0, 0]);
    const b = loupeLayout(FIT, [1, 1], W, H, R, 0, 4000, 3000);
    expect([b.left, b.top, b.bgX, b.bgY]).toEqual([W - R, H - R, 2 * R - 4000, 2 * R - 3000]);
  });
  test('zoom moves the lens with the stage, and a finger lift raises it', () => {
    const v = zoomAt(FIT, 2, 0, 0, W, H);
    expect(loupeLayout(v, [0.25, 0.25], W, H, R, 0, 4000, 3000).left).toBe(400);
    expect(loupeLayout(FIT, [0.5, 0.5], W, H, R, 96, 4000, 3000).top).toBe(204);
  });
  test('an image smaller than the lens sits in its middle', () => {
    const l = loupeLayout(FIT, [0.9, 0.1], W, H, R, 0, 100, 120);
    expect([l.bgX, l.bgY]).toEqual([30, 20]);
  });
});
