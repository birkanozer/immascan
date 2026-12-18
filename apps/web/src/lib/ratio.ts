/** Two photos count as the same shape when their width/height ratios differ by at most this share. */
const SAME_RATIO = 0.02;

export const sameRatio = (a: number, b: number) => Math.abs(a / b - 1) <= SAME_RATIO;

/** Aspect ratio of two photos shown side by side in one box: each fits its half by the narrower
 * (taller) of the two, so neither is cropped or stretched. */
export const sidesRatio = (a: number, b: number) => 2 * Math.min(a, b);
