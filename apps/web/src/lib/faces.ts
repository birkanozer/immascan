// Face boxes are normalised (0..1) on the oriented photo, like the API stores them.
export type Box = {x: number; y: number; w: number; h: number};
export type Stage = 'childhood' | 'youth' | 'adulthood' | 'unknown';
export const stages: Stage[] = ['childhood', 'youth', 'adulthood', 'unknown'];
/** `auto_person_id`: an automatic, unconfirmed tag (shown as "auto"; never a recognition sample). */
export type Face = {id: string; box: Box; sample_id: string; person_id: string | null; stage: Stage; confirmed: boolean; auto_person_id: string | null};
export type Suggestion = {person_id: string; score: number; band: 'likely' | 'maybe'};
export type Person = {id: string; name: string; note: string | null; birth_year: number | null; samples: Record<Stage, number>};

export const MIN = 0.02; // the API refuses smaller boxes
export const START: Box = {x: 0.4, y: 0.4, w: 0.2, h: 0.2};
export const STEP = 0.01;

const clamp01 = (v: number, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, v));

/** Keep a box inside the photo and at least MIN wide and high. */
export function fit(b: Box): Box {
  const w = clamp01(b.w, MIN, 1);
  const h = clamp01(b.h, MIN, 1);
  return {x: clamp01(b.x, 0, 1 - w), y: clamp01(b.y, 0, 1 - h), w, h};
}

/** The box spanned by two corner points, in either drag direction. */
export const boxBetween = (a: [number, number], b: [number, number]): Box =>
  fit({x: Math.min(a[0], b[0]), y: Math.min(a[1], b[1]), w: Math.abs(a[0] - b[0]), h: Math.abs(a[1] - b[1])});

export const move = (b: Box, dx: number, dy: number): Box => fit({...b, x: b.x + dx, y: b.y + dy});

/** Grow or shrink around the centre, so the face stays under the box. */
export const resize = (b: Box, dw: number, dh: number): Box =>
  fit({x: b.x - dw / 2, y: b.y - dh / 2, w: b.w + dw, h: b.h + dh});

export const percent = (score: number) => Math.round(score * 100);
