/** "Show what changed": where two looks of the same photo (RGBA buffers of one size) differ
 * visibly, as the one or two most obvious regions. */

/** A pixel counts as changed when a channel moved by at least this many levels of 255: about the
 * smallest step people notice in mid-tones on an ordinary screen (roughly ΔE 2–3). Two presets that
 * only differ by rounding (measured: mean 0.3, max 1 level) and JPEG noise stay below it. */
export const NOISE_FLOOR = 6;
/** A grid cell counts as changed when this share of its pixels did: lone pixels are noise. */
const MIN_SHARE = 0.1;
/** Cells along the photo's long side: changed pixels are grouped on this coarse grid. */
const GRID = 32;
/** A region is shown only when its score reaches this share of the strongest one's. */
const KEEP = 0.5;

/** A changed region's box in pixels of the input; `score` is its area times its strength. */
export type Region = {x: number; y: number; w: number; h: number; score: number};

/** Up to `top` regions where `a` and `b` (w x h RGBA) differ visibly, strongest first, leaving out
 * any whose score is under `KEEP` of the strongest; [] when none. */
export function diffRegions(a: Uint8ClampedArray, b: Uint8ClampedArray, w: number, h: number, top = 2): Region[] {
  const cell = Math.max(1, Math.ceil(Math.max(w, h) / GRID));
  const gw = Math.ceil(w / cell);
  const gh = Math.ceil(h / cell);
  const count = new Uint32Array(gw * gh);
  const sum = new Float64Array(gw * gh);
  for (let y = 0; y < h; y++) {
    const row = Math.floor(y / cell) * gw;
    for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4;
      const d = Math.max(Math.abs(a[i] - b[i]), Math.abs(a[i + 1] - b[i + 1]), Math.abs(a[i + 2] - b[i + 2]));
      if (d < NOISE_FLOOR) continue;
      const c = row + Math.floor(x / cell);
      count[c]++;
      sum[c] += d;
    }
  }
  const on = (c: number) => {
    const cx = c % gw;
    const cy = (c - cx) / gw;
    return count[c] > 0 && count[c] >= MIN_SHARE * Math.min(cell, w - cx * cell) * Math.min(cell, h - cy * cell);
  };

  const seen = new Uint8Array(gw * gh);
  const regions: Region[] = [];
  for (let start = 0; start < gw * gh; start++) {
    if (seen[start] || !on(start)) continue;
    seen[start] = 1;
    const stack = [start];
    let [x0, y0, x1, y1, score] = [gw, gh, 0, 0, 0];
    while (stack.length) {
      const c = stack.pop()!;
      const cx = c % gw;
      const cy = (c - cx) / gw;
      [x0, y0, x1, y1] = [Math.min(x0, cx), Math.min(y0, cy), Math.max(x1, cx), Math.max(y1, cy)];
      score += sum[c];
      const next = [cx > 0 && c - 1, cx < gw - 1 && c + 1, cy > 0 && c - gw, cy < gh - 1 && c + gw];
      for (const n of next) {
        if (n === false || seen[n] || !on(n)) continue;
        seen[n] = 1;
        stack.push(n);
      }
    }
    regions.push({x: x0 * cell, y: y0 * cell, w: Math.min(w, (x1 + 1) * cell) - x0 * cell, h: Math.min(h, (y1 + 1) * cell) - y0 * cell, score});
  }
  regions.sort((p, q) => q.score - p.score);
  return regions.filter((r) => r.score >= KEEP * regions[0].score).slice(0, top);
}
