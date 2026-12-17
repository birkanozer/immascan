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
  lift: number | null;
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
  lift: number;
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
  lift: null,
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
  lift: {min: 0.5, max: 1, step: 0.05},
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

/** Restoration presets (API `Preset`), in the order the picker lists them. */
export const PRESETS = ['faded', 'cast', 'bw', 'sepia', 'dark'] as const;
export type Preset = (typeof PRESETS)[number];
/** For each preset, the others that look the same on one photo (API `GET /photos/{id}/colour/presets`). */
export type Alike = Partial<Record<Preset, Preset[]>>;
/** The earlier preset in the strip that looks the same as `preset` on this photo ("same as …"), or null. */
export const sameAs = (preset: Preset, alike: Alike | undefined): Preset | null =>
  PRESETS.slice(0, PRESETS.indexOf(preset)).find((q) => alike?.[preset]?.includes(q)) ?? null;
/** The preset new photos start from (Settings, an album): a fixed one, or picked per photo. */
export type DefaultPreset = Preset | 'auto';
/** Whether new photos keep their print's tone (API `KeepTone`): the preset's own, always, never. */
export const KEEP_TONES = ['preset', 'always', 'never'] as const;
export type KeepTone = (typeof KEEP_TONES)[number];

/** The automatic choice for a photo and the measurements behind it (API `Pick`). */
export type AutoPick = {
  preset: Preset | null;
  reason: 'dark' | 'toned' | 'grey' | 'cast' | 'faded' | 'drift' | 'fine';
  keep_tone: boolean;
  lightness: number;
  white: number;
  chroma: number;
  hue_spread: number;
  variety: number;
  tone: number;
  tone_hue: number;
  fade: number;
  limits?: Record<string, number>; // the thresholds the rules used (missing on picks made before)
};

export type ColourSettings = {enabled: boolean; strength: number; clahe: boolean; advanced: Advanced; preset: Preset; keep_tone: boolean | null};

/** Whether the tone is kept: the photo's own choice, else the preset's (only Sepia keeps it). */
export const keepsTone = (c: Pick<ColourSettings, 'preset' | 'keep_tone'>) => c.keep_tone ?? c.preset === 'sepia';

/** Message key and values for "chosen because …": the reason with the measurements it rests on,
 * rounded, and the thresholds the API sent with the pick as `limit_<name>` (never typed into
 * the messages, so tuning a threshold cannot leave a stale number in the UI). */
export function pickReason(pick: AutoPick): {key: string; values: Record<string, number>} {
  const r = (v: number, d = 0) => Number(v.toFixed(d));
  const limits = Object.fromEntries(Object.entries(pick.limits ?? {}).map(([k, v]) => [`limit_${k}`, v]));
  return {
    key: `reason_${pick.reason}`,
    values: {lightness: r(pick.lightness), white: r(pick.white), chroma: r(pick.chroma), tone: r(pick.tone), hue: r(pick.tone_hue), spread: r(pick.hue_spread, 2), fade: r(pick.fade, 2), ...limits},
  };
}

/** The settings the automatic pick stands for: its preset applied (a toned print keeps its tone), or off. */
export function pickSettings(pick: AutoPick, current: Preset): {enabled: boolean; preset: Preset; keep_tone: boolean | null} {
  return {enabled: pick.preset !== null, preset: pick.preset ?? current, keep_tone: pick.keep_tone ? true : null};
}

/** An unsaved Advanced draft belongs to the preset and tone it was made on (`gen` counts the
 * switches): after a switch it is dropped, never saved onto the new preset. */
export type Draft = {gen: number; values: Partial<Advanced>};
export const liveDraft = (draft: Draft, gen: number): Partial<Advanced> => (draft.gen === gen ? draft.values : {});

/** Whether the photo still has what the automatic pick chose (the user may have switched). */
export function pickInEffect(c: Pick<ColourSettings, 'enabled' | 'preset' | 'keep_tone'>, pick: AutoPick): boolean {
  const auto = pickSettings(pick, c.preset);
  return c.enabled === auto.enabled && (!auto.enabled || (c.preset === auto.preset && keepsTone(c) === keepsTone(auto)));
}

/** The look with another preset: a preset is the starting values of the Advanced steps, so switching
 * drops the overrides, and the tone choice goes back to the default (the server resolves null). */
export const withPreset = <C extends ColourSettings>(c: C, preset: Preset): C => ({...c, preset, keep_tone: null, advanced: NO_ADVANCED});

/** Same colour settings, whatever the key order (the server's answer and a local copy). */
export const sameColour = (a: ColourSettings, b: ColourSettings) =>
  a.enabled === b.enabled &&
  a.strength === b.strength &&
  a.clahe === b.clahe &&
  a.preset === b.preset &&
  keepsTone(a) === keepsTone(b) &&
  (Object.keys(NO_ADVANCED) as AdvancedKey[]).every((k) => (a.advanced[k] ?? null) === (b.advanced[k] ?? null));

/** Query key part for the colour table: only what changes it (on/off, the preset, the raw tone choice (the server resolves null) and
 * the Advanced values; strength is blended in the browser, CLAHE is left to the render). */
export const lutKey = (c: ColourSettings) =>
  c.enabled ? [c.preset, c.keep_tone ?? 'default', ...(Object.keys(NO_ADVANCED) as AdvancedKey[]).map((k) => c.advanced[k] ?? null)].join(',') : 'off';
