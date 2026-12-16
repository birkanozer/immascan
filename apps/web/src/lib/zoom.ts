/** Zoom and pan of the Review photo: the stage is drawn at `translate(x, y) scale(scale)` with
 * its origin at the top left, inside a frame of `w` x `h` px that it always covers. */
export type View = {scale: number; x: number; y: number};

export const FIT: View = {scale: 1, x: 0, y: 0};
export const MAX_SCALE = 8;
export const STEP = 1.5; // one button press or key
export const NUDGE = 0.02; // one arrow key: the loupe point moves this share of the photo

const clampTo = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

/** Keep the stage covering the frame (no empty edge shows). */
export function clampView(v: View, w: number, h: number): View {
  const scale = clampTo(v.scale, 1, MAX_SCALE);
  return {scale, x: clampTo(v.x, w - w * scale, 0), y: clampTo(v.y, h - h * scale, 0)};
}

/** Zoom by `factor` keeping the frame point (px, py) where it is (the pointer, a pinch's middle). */
export function zoomAt(v: View, factor: number, px: number, py: number, w: number, h: number): View {
  const scale = clampTo(v.scale * factor, 1, MAX_SCALE);
  const k = scale / v.scale;
  return clampView({scale, x: px - (px - v.x) * k, y: py - (py - v.y) * k}, w, h);
}

export const panBy = (v: View, dx: number, dy: number, w: number, h: number): View => clampView({...v, x: v.x + dx, y: v.y + dy}, w, h);

/** The photo point (0..1) under the frame point (px, py). */
export function toPhoto(v: View, px: number, py: number, w: number, h: number): [number, number] {
  return [clampTo((px - v.x) / v.scale / w, 0, 1), clampTo((py - v.y) / v.scale / h, 0, 1)];
}

/** Pan as little as needed so the photo point (nx, ny) is inside the frame's middle 80 %. */
export function keepInView(v: View, nx: number, ny: number, w: number, h: number): View {
  const sx = v.x + nx * w * v.scale;
  const sy = v.y + ny * h * v.scale;
  const dx = sx < 0.1 * w ? 0.1 * w - sx : sx > 0.9 * w ? 0.9 * w - sx : 0;
  const dy = sy < 0.1 * h ? 0.1 * h - sy : sy > 0.9 * h ? 0.9 * h - sy : 0;
  return panBy(v, dx, dy, w, h);
}

/** Wheel delta to a zoom factor (a mouse notch of 100 px ≈ x1.2; trackpads send small deltas). */
export const wheelFactor = (deltaY: number) => Math.exp(-deltaY / 550);

/** Where the loupe lens sits in the frame (px, kept inside it) and how its background image is
 * offset so the photo point (nx, ny) is under the lens centre, kept covering the lens. `imgW` x
 * `imgH` is the image's size in CSS px; `lift` raises the lens above a finger. */
export function loupeLayout(
  v: View,
  p: [number, number],
  w: number,
  h: number,
  radius: number,
  lift: number,
  imgW: number,
  imgH: number,
): {left: number; top: number; bgX: number; bgY: number} {
  const inside = (pos: number, size: number) => Math.min(Math.max(pos, Math.min(size / 2, radius)), Math.max(size / 2, size - radius));
  const d = radius * 2;
  const cover = (n: number, img: number) => (img <= d ? (d - img) / 2 : Math.min(0, Math.max(d - img, radius - n * img))); // a small image sits in the middle
  return {
    left: inside(v.x + p[0] * w * v.scale, w),
    top: inside(v.y + p[1] * h * v.scale - lift, h),
    bgX: cover(p[0], imgW),
    bgY: cover(p[1], imgH),
  };
}
