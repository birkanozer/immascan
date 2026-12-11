/** The global colour steps as the API sends them (`POST /photos/{id}/colour/lut`): an n³ table of
 * RGB bytes, entry ((r * n) + g) * n + b for the input colour (r, g, b) / (n - 1) at full
 * strength. The browser only looks colours up in it; the colour maths stays on the server. */
export type Lut = {n: number; table: Uint8Array};

/** Map RGBA pixels through the table (trilinear between its entries) and blend with the input
 * by `strength` (0..1), the same blend the server's render uses. Alpha is copied. */
export function applyLut(src: Uint8ClampedArray, out: Uint8ClampedArray, lut: Lut, strength: number): void {
  const {n, table} = lut;
  const k = (n - 1) / 255;
  const n2 = n * n;
  for (let i = 0; i < src.length; i += 4) {
    const r = src[i] * k;
    const g = src[i + 1] * k;
    const b = src[i + 2] * k;
    const r0 = Math.min(Math.floor(r), n - 2);
    const g0 = Math.min(Math.floor(g), n - 2);
    const b0 = Math.min(Math.floor(b), n - 2);
    const fr = r - r0;
    const fg = g - g0;
    const fb = b - b0;
    const p000 = (r0 * n2 + g0 * n + b0) * 3;
    const p001 = p000 + 3;
    const p010 = p000 + n * 3;
    const p011 = p010 + 3;
    const p100 = p000 + n2 * 3;
    const p101 = p100 + 3;
    const p110 = p100 + n * 3;
    const p111 = p110 + 3;
    for (let c = 0; c < 3; c++) {
      const v00 = table[p000 + c] + (table[p001 + c] - table[p000 + c]) * fb;
      const v01 = table[p010 + c] + (table[p011 + c] - table[p010 + c]) * fb;
      const v10 = table[p100 + c] + (table[p101 + c] - table[p100 + c]) * fb;
      const v11 = table[p110 + c] + (table[p111 + c] - table[p110 + c]) * fb;
      const v0 = v00 + (v01 - v00) * fg;
      const v1 = v10 + (v11 - v10) * fg;
      const mapped = v0 + (v1 - v0) * fr;
      out[i + c] = src[i + c] + (mapped - src[i + c]) * strength; // Uint8ClampedArray rounds
    }
    out[i + 3] = src[i + 3];
  }
}
