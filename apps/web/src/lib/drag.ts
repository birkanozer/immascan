/** Compare-divider drag math: moves relative to where the divider started, never jumping to the pointer. */

const clamp01 = (v: number) => Math.min(1, Math.max(0, v));

/** New divider fraction (0..1) after dragging horizontally from `startX` to `x` across `width` px. */
export function dividerAfterDrag(start: number, startX: number, x: number, width: number): number {
  if (width <= 0) return clamp01(start);
  return clamp01(start + (x - startX) / width);
}

/**
 * True when pointer `(x, y)` falls on the divider handle at `(divider * width, height / 2)` within
 * `slopPx`. When `y` and `height` are given, checks both axes so vertical scrolling along the
 * divider line away from the handle does not move the split.
 */
export function hitsHandle(
  divider: number,
  x: number,
  width: number,
  slopPx: number,
  y?: number,
  height?: number,
): boolean {
  if (width <= 0 || slopPx < 0) return false;
  if (Math.abs(x - divider * width) > slopPx) return false;
  if (y !== undefined && height !== undefined) {
    if (height <= 0) return false;
    return Math.abs(y - height / 2) <= slopPx;
  }
  return true;
}
