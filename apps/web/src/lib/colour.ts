/** The Advanced colour steps (API `AdvancedIn`): each is automatic (null) or set by the user.
 * Ranges and steps mirror the API's validation, which is what the pipeline is built for. */
export type Advanced = {
  black_pct: number | null;
  white_pct: number | null;
  balance: number | null;
  gamma_r: number | null;
  gamma_g: number | null;
  gamma_b: number | null;
  l_black: number | null;
  l_white: number | null;
  clahe_clip: number | null;
};
export type AdvancedKey = keyof Advanced;
export type ColourAuto = {
  black_pct: number;
  white_pct: number;
  balance: number;
  paper: boolean;
  gamma: [number, number, number];
  l_black: number;
  l_white: number;
  clahe_clip: number;
  fade: number;
};

export const NO_ADVANCED: Advanced = {
  black_pct: null,
  white_pct: null,
  balance: null,
  gamma_r: null,
  gamma_g: null,
  gamma_b: null,
  l_black: null,
  l_white: null,
  clahe_clip: null,
};

export const RANGES: Record<AdvancedKey, {min: number; max: number; step: number}> = {
  black_pct: {min: 0, max: 10, step: 0.1},
  white_pct: {min: 90, max: 100, step: 0.1},
  balance: {min: 0, max: 100, step: 5},
  gamma_r: {min: 0.6, max: 1.6, step: 0.05},
  gamma_g: {min: 0.6, max: 1.6, step: 0.05},
  gamma_b: {min: 0.6, max: 1.6, step: 0.05},
  l_black: {min: 0, max: 40, step: 1},
  l_white: {min: 60, max: 100, step: 1},
  clahe_clip: {min: 0.5, max: 5, step: 0.1},
};

/** The automatic value of a step, from `GET /photos/{id}/colour/auto`. */
export function autoValue(auto: ColourAuto, key: AdvancedKey): number {
  const gamma = {gamma_r: 0, gamma_g: 1, gamma_b: 2} as const;
  return key in gamma ? auto.gamma[gamma[key as keyof typeof gamma]] : (auto[key as Exclude<AdvancedKey, keyof typeof gamma>] as number);
}

/** What a slider shows and a number the API accepts: snapped to the step, kept inside the range. */
export function clampStep(key: AdvancedKey, v: number): number {
  const {min, max, step} = RANGES[key];
  const snapped = Math.round(v / step) * step;
  return Math.min(max, Math.max(min, Number(snapped.toFixed(2))));
}

type ColourSettings = {enabled: boolean; strength: number; clahe: boolean; advanced: Advanced};

/** Same colour settings, whatever the key order (the server's answer and a local copy). */
export const sameColour = (a: ColourSettings, b: ColourSettings) =>
  a.enabled === b.enabled &&
  a.strength === b.strength &&
  a.clahe === b.clahe &&
  (Object.keys(NO_ADVANCED) as AdvancedKey[]).every((k) => (a.advanced[k] ?? null) === (b.advanced[k] ?? null));

/** Query key part for the colour table: only what changes it (on/off and the Advanced values;
 * strength is blended in the browser, CLAHE is left to the render). */
export const lutKey = (c: ColourSettings) =>
  c.enabled ? (Object.keys(NO_ADVANCED) as AdvancedKey[]).map((k) => c.advanced[k] ?? null).join(',') : 'off';
