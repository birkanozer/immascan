import {type AdvancedKey, type ColourSettings, keepsTone, type Preset} from './colour';

/** Stable display order of Advanced overrides (matches ColourAdvanced). */
export const ADVANCED_ORDER: readonly AdvancedKey[] = [
  'black_pct',
  'white_pct',
  'balance',
  'gamma_r',
  'gamma_g',
  'gamma_b',
  'l_black',
  'l_white',
  'lift',
  'clahe_clip',
];

export type SettingDiff =
  | {key: 'enabled'; from: boolean; to: boolean}
  | {key: 'preset'; from: Preset; to: Preset}
  | {key: 'keep_tone'; from: boolean; to: boolean}
  | {key: 'clahe'; from: boolean; to: boolean}
  | {key: 'strength'; from: number; to: number}
  | {key: AdvancedKey; from: number | null; to: number | null};

export type SettingKey = SettingDiff['key'];

export type PresetKey = `preset_${Preset}`;

export type LookLabel = {
  /** Message key under `restore` (e.g. `'preset_faded'`), or `null` when restoration is off / original. */
  presetKey: PresetKey | null;
  /** Count of differing settings other than the preset (for the "+N" chip). */
  extra: number;
};

const isOn = (c: ColourSettings | null): c is ColourSettings => Boolean(c?.enabled);
const isDiffList = (x: readonly SettingDiff[] | ColourSettings | null): x is readonly SettingDiff[] => Array.isArray(x);

/** Effective value of an Advanced override, ignoring inactive ones (`clahe_clip` without `clahe`,
 * `balance` when tone is kept). */
export const effectiveAdvanced = (side: ColourSettings, key: AdvancedKey, toneKept = keepsTone(side)): number | null => {
  if (key === 'clahe_clip' && !side.clahe) return null;
  if (key === 'balance' && toneKept) return null;
  return side.advanced[key] ?? null;
};

/** Settings that differ between two colour looks, in a stable display order: preset, resolved
 * keep-tone (`keepsTone`), local contrast (`clahe`), strength, and each active Advanced override
 * (`clahe_clip` is inactive without `clahe`; `balance` is inactive when tone is kept).
 * Identical settings are omitted; when one side is off/original, only `enabled` is reported. */
export function differingSettings(a: ColourSettings | null, b: ColourSettings | null): SettingDiff[] {
  const aOn = isOn(a);
  const bOn = isOn(b);
  if (!aOn && !bOn) return [];
  if (!aOn || !bOn) return [{key: 'enabled', from: aOn, to: bOn}];

  const rows: SettingDiff[] = [];
  if (a.preset !== b.preset) rows.push({key: 'preset', from: a.preset, to: b.preset});
  const toneA = keepsTone(a);
  const toneB = keepsTone(b);
  if (toneA !== toneB) rows.push({key: 'keep_tone', from: toneA, to: toneB});
  if (a.clahe !== b.clahe) rows.push({key: 'clahe', from: a.clahe, to: b.clahe});
  if (a.strength !== b.strength) rows.push({key: 'strength', from: a.strength, to: b.strength});
  for (const key of ADVANCED_ORDER) {
    const from = effectiveAdvanced(a, key, toneA);
    const to = effectiveAdvanced(b, key, toneB);
    if (from !== to) rows.push({key, from, to});
  }
  return rows;
}

/** One-line label for one side of the compare view: the preset name key plus the count N of
 * other differing settings (excluding `preset` itself and `enabled`). `others` may be either
 * the rows returned by `differingSettings` or the other side's look. */
export function lookLabel(look: ColourSettings | null, others: readonly SettingDiff[] | ColourSettings | null): LookLabel {
  if (!isOn(look)) return {presetKey: null, extra: 0};
  const diffs = isDiffList(others) ? others : differingSettings(look, others);
  const extra = diffs.filter((d) => d.key !== 'preset' && d.key !== 'enabled').length;
  return {presetKey: `preset_${look.preset}`, extra};
}

/** The compare bar's labels: A (or Before) is named by its slot and preset only, so a later edit of
 * Now never changes it; the +N count of differing settings sits on the Now side alone. */
export function compareLabels(left: ColourSettings | null, right: ColourSettings | null): {leftLabel: LookLabel; rightLabel: LookLabel; diffs: SettingDiff[]} {
  const diffs = differingSettings(left, right);
  return {leftLabel: lookLabel(left, []), rightLabel: lookLabel(right, diffs), diffs};
}

export type DiffValueFormat =
  | {kind: 'key'; key: string}
  | {kind: 'percent'; value: number}
  | {kind: 'number'; value: number};

export type DiffRowDescriptor = {
  key: SettingKey;
  labelKey: string;
  from: DiffValueFormat;
  to: DiffValueFormat;
};

const ADVANCED_LABELS: Record<AdvancedKey, {label: string; percent?: boolean}> = {
  black_pct: {label: 'restore.advanced.blackPoint', percent: true},
  white_pct: {label: 'restore.advanced.whitePoint', percent: true},
  balance: {label: 'restore.advanced.balance', percent: true},
  gamma_r: {label: 'restore.advanced.gammaR'},
  gamma_g: {label: 'restore.advanced.gammaG'},
  gamma_b: {label: 'restore.advanced.gammaB'},
  l_black: {label: 'restore.advanced.lBlack'},
  l_white: {label: 'restore.advanced.lWhite'},
  lift: {label: 'restore.advanced.lift'},
  clahe_clip: {label: 'restore.advanced.claheClip'},
};

const boolValue = (v: boolean): DiffValueFormat => ({kind: 'key', key: v ? 'compare.on' : 'compare.off'});

const advancedValue = (v: number | null, percent?: boolean): DiffValueFormat =>
  v === null ? {kind: 'key', key: 'restore.advanced.automatic'} : percent ? {kind: 'percent', value: v} : {kind: 'number', value: v};

/** Translation keys and value formats for one differing-setting row ("A → Now") in the popover. */
export function describeSettingDiff(diff: SettingDiff): DiffRowDescriptor {
  switch (diff.key) {
    case 'enabled':
      return {key: diff.key, labelKey: 'restore.colour', from: boolValue(diff.from), to: boolValue(diff.to)};
    case 'preset':
      return {
        key: diff.key,
        labelKey: 'restore.preset',
        from: {kind: 'key', key: `restore.preset_${diff.from}`},
        to: {kind: 'key', key: `restore.preset_${diff.to}`},
      };
    case 'keep_tone':
      return {key: diff.key, labelKey: 'restore.keepTone', from: boolValue(diff.from), to: boolValue(diff.to)};
    case 'clahe':
      return {key: diff.key, labelKey: 'restore.clahe', from: boolValue(diff.from), to: boolValue(diff.to)};
    case 'strength':
      return {
        key: diff.key,
        labelKey: 'compare.settingStrength',
        from: {kind: 'percent', value: diff.from},
        to: {kind: 'percent', value: diff.to},
      };
    default: {
      const meta = ADVANCED_LABELS[diff.key];
      return {
        key: diff.key,
        labelKey: meta.label,
        from: advancedValue(diff.from, meta.percent),
        to: advancedValue(diff.to, meta.percent),
      };
    }
  }
}
