// Dust mask pixels as canvas RGBA: the API's grey PNG (255 = defect) <-> an overlay where a
// defect is opaque red and the rest transparent (the canvas is shown half transparent).

/** Grey mask (RGBA, any channel) -> red overlay, in place. */
export function toOverlay(px: Uint8ClampedArray): Uint8ClampedArray {
  for (let i = 0; i < px.length; i += 4) {
    const on = px[i] > 127;
    px[i] = 255;
    px[i + 1] = 0;
    px[i + 2] = 0;
    px[i + 3] = on ? 255 : 0;
  }
  return px;
}

/** Red overlay (RGBA) -> grey mask, opaque, in place. Brush edges count from half alpha. */
export function toMask(px: Uint8ClampedArray): Uint8ClampedArray {
  for (let i = 0; i < px.length; i += 4) {
    const v = px[i + 3] > 127 ? 255 : 0;
    px[i] = v;
    px[i + 1] = v;
    px[i + 2] = v;
    px[i + 3] = 255;
  }
  return px;
}

/** A pointer position in canvas pixels, for a canvas drawn scaled into `box`. */
export function canvasPoint(clientX: number, clientY: number, box: DOMRect, width: number, height: number): [number, number] {
  return [((clientX - box.left) * width) / box.width, ((clientY - box.top) * height) / box.height];
}

const ARROWS: Record<string, [number, number]> = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]};

/** The keyboard brush cursor after an arrow key (`step` canvas px), kept on the canvas;
 * null for any other key. */
export function moveCursor(pos: [number, number], key: string, step: number, width: number, height: number): [number, number] | null {
  const d = ARROWS[key];
  if (!d) return null;
  return [Math.min(width - 1, Math.max(0, pos[0] + d[0] * step)), Math.min(height - 1, Math.max(0, pos[1] + d[1] * step))];
}
