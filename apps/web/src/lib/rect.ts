// Rects are in scan px; angle in degrees, clockwise on screen (y down), as the API stores them.
export type Rect = {cx: number; cy: number; w: number; h: number; angle: number};
export type Point = [number, number];

export const MIN_SIDE = 8; // the API refuses smaller boxes

const rad = (deg: number) => (deg * Math.PI) / 180;

/** Angle in [-180, 180). */
export const normAngle = (deg: number) => ((((deg + 180) % 360) + 360) % 360) - 180;

function turn([x, y]: Point, deg: number): Point {
  const c = Math.cos(rad(deg));
  const s = Math.sin(rad(deg));
  return [x * c - y * s, x * s + y * c];
}

/** Corners clockwise from the top left of the unrotated box. */
export function corners(r: Rect): Point[] {
  return (
    [
      [-1, -1],
      [1, -1],
      [1, 1],
      [-1, 1],
    ] as Point[]
  ).map(([sx, sy]) => {
    const [x, y] = turn([(sx * r.w) / 2, (sy * r.h) / 2], r.angle);
    return [r.cx + x, r.cy + y];
  });
}

/** Drag corner `i` to `p`; the opposite corner stays put. */
export function resizeCorner(r: Rect, i: number, p: Point): Rect {
  const [ox, oy] = corners(r)[(i + 2) % 4];
  const [dx, dy] = turn([p[0] - ox, p[1] - oy], -r.angle);
  const u = Math.sign(dx || 1) * Math.max(MIN_SIDE, Math.abs(dx));
  const v = Math.sign(dy || 1) * Math.max(MIN_SIDE, Math.abs(dy));
  const [mx, my] = turn([u / 2, v / 2], r.angle);
  return {...r, cx: ox + mx, cy: oy + my, w: Math.abs(u), h: Math.abs(v)};
}

/** Angle that puts the rotate handle (above the top edge) under the pointer. */
export const angleTo = (r: Rect, [x, y]: Point) =>
  normAngle((Math.atan2(y - r.cy, x - r.cx) * 180) / Math.PI + 90);

/** Keep the centre on the page (the API checks it) and the size sane. */
export function clamp(r: Rect, width: number, height: number): Rect {
  const limit = Math.hypot(width, height);
  return {
    cx: Math.min(width, Math.max(0, r.cx)),
    cy: Math.min(height, Math.max(0, r.cy)),
    w: Math.min(limit, Math.max(MIN_SIDE, r.w)),
    h: Math.min(limit, Math.max(MIN_SIDE, r.h)),
    angle: normAngle(r.angle),
  };
}
