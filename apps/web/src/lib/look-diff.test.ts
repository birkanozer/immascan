import {describe, expect, test} from 'bun:test';
import en from '../../messages/en.json';
import tr from '../../messages/tr.json';
import {type AdvancedKey, type ColourSettings, NO_ADVANCED} from './colour';
import {ADVANCED_ORDER, compareLabels, describeSettingDiff, differingSettings, lookLabel, type SettingDiff} from './look-diff';
import {frozenLook, leftSide, pinLook} from './looks';

const makeLook = (overrides: Partial<ColourSettings> = {}): ColourSettings => ({
  enabled: true,
  preset: 'faded',
  keep_tone: null,
  clahe: false,
  strength: 100,
  advanced: {...NO_ADVANCED},
  ...overrides,
});

describe('differingSettings', () => {
  test('identical looks produce an empty list', () => {
    const a = makeLook({advanced: {...NO_ADVANCED, gamma_r: 1.1}});
    const b = makeLook({advanced: {...NO_ADVANCED, gamma_r: 1.1}});
    expect(differingSettings(a, b)).toEqual([]);
  });

  test('keep_tone is resolved via keepsTone (preset default equals explicit value)', () => {
    expect(differingSettings(makeLook({preset: 'sepia', keep_tone: null}), makeLook({preset: 'sepia', keep_tone: true}))).toEqual([]);
    expect(differingSettings(makeLook({preset: 'faded', keep_tone: null}), makeLook({preset: 'faded', keep_tone: false}))).toEqual([]);
  });

  test('preset + tone + clahe changes return 3 rows in display order', () => {
    const a = makeLook({preset: 'faded', keep_tone: null, clahe: false});
    const b = makeLook({preset: 'sepia', keep_tone: null, clahe: true});
    expect(differingSettings(a, b)).toEqual([
      {key: 'preset', from: 'faded', to: 'sepia'},
      {key: 'keep_tone', from: false, to: true},
      {key: 'clahe', from: false, to: true},
    ]);
  });

  test('strength and Advanced values follow stable display order regardless of key order', () => {
    const a = makeLook({
      clahe: true,
      strength: 80,
      advanced: {...NO_ADVANCED, clahe_clip: 2.0, black_pct: 1.0},
    });
    const b = makeLook({
      clahe: true,
      strength: 60,
      advanced: {
        lift: 0.75,
        clahe_clip: 3.0,
        l_white: 95,
        l_black: null,
        gamma_b: null,
        gamma_g: null,
        gamma_r: 1.2,
        balance: null,
        white_pct: null,
        black_pct: null,
      },
    });
    const rows = differingSettings(a, b);
    expect(rows).toEqual([
      {key: 'strength', from: 80, to: 60},
      {key: 'black_pct', from: 1.0, to: null},
      {key: 'gamma_r', from: null, to: 1.2},
      {key: 'l_white', from: null, to: 95},
      {key: 'lift', from: null, to: 0.75},
      {key: 'clahe_clip', from: 2.0, to: 3.0},
    ]);
    // ADVANCED_ORDER covers every key of NO_ADVANCED
    expect([...ADVANCED_ORDER].sort()).toEqual((Object.keys(NO_ADVANCED) as AdvancedKey[]).sort());
  });

  test('inactive clahe_clip and balance overrides are ignored when their feature is off', () => {
    // clahe off: stored clahe_clip produces no phantom diff or +N chip
    const claheOffWithClip = makeLook({clahe: false, advanced: {...NO_ADVANCED, clahe_clip: 3.0}});
    const claheOffReset = makeLook({clahe: false});
    expect(differingSettings(claheOffWithClip, claheOffReset)).toEqual([]);
    expect(lookLabel(claheOffWithClip, claheOffReset)).toEqual({presetKey: 'preset_faded', extra: 0});

    // turning clahe on exposes the active non-default clahe_clip against inactive side A
    const claheOnWithClip = makeLook({clahe: true, advanced: {...NO_ADVANCED, clahe_clip: 3.0}});
    expect(differingSettings(claheOffWithClip, claheOnWithClip)).toEqual([
      {key: 'clahe', from: false, to: true},
      {key: 'clahe_clip', from: null, to: 3.0},
    ]);

    // keep_tone on (explicit or sepia preset default): stored balance is inactive
    const toneKeptWithBal = makeLook({preset: 'faded', keep_tone: true, advanced: {...NO_ADVANCED, balance: 40}});
    const toneKeptReset = makeLook({preset: 'faded', keep_tone: true});
    expect(differingSettings(toneKeptWithBal, toneKeptReset)).toEqual([]);

    const sepiaWithBal = makeLook({preset: 'sepia', keep_tone: null, advanced: {...NO_ADVANCED, balance: 40}});
    const sepiaReset = makeLook({preset: 'sepia', keep_tone: null});
    expect(differingSettings(sepiaWithBal, sepiaReset)).toEqual([]);

    // turning keep_tone off activates the stored balance override
    const toneOffWithBal = makeLook({preset: 'faded', keep_tone: false, advanced: {...NO_ADVANCED, balance: 40}});
    expect(differingSettings(toneKeptWithBal, toneOffWithBal)).toEqual([
      {key: 'keep_tone', from: true, to: false},
      {key: 'balance', from: null, to: 40},
    ]);
  });

  test('off or original looks report only enabled when one side is on', () => {
    const offA = makeLook({enabled: false, preset: 'faded'});
    const offB = makeLook({enabled: false, preset: 'bw'});
    const on = makeLook({enabled: true, preset: 'cast', clahe: true, strength: 70});

    expect(differingSettings(offA, offB)).toEqual([]);
    expect(differingSettings(null, offA)).toEqual([]);
    expect(differingSettings(offA, on)).toEqual([{key: 'enabled', from: false, to: true}]);
    expect(differingSettings(null, on)).toEqual([{key: 'enabled', from: false, to: true}]);
    expect(differingSettings(on, null)).toEqual([{key: 'enabled', from: true, to: false}]);
  });
});

describe('lookLabel', () => {
  test('counts differing settings other than preset', () => {
    const a = makeLook({preset: 'faded', keep_tone: null, clahe: false});
    const b = makeLook({preset: 'sepia', keep_tone: null, clahe: true});
    const diffs = differingSettings(a, b); // preset, keep_tone, clahe

    expect(lookLabel(a, diffs)).toEqual({presetKey: 'preset_faded', extra: 2});
    expect(lookLabel(b, diffs)).toEqual({presetKey: 'preset_sepia', extra: 2});
    expect(lookLabel(a, b)).toEqual({presetKey: 'preset_faded', extra: 2});
    expect(lookLabel(b, a)).toEqual({presetKey: 'preset_sepia', extra: 2});
  });

  test('preset-only change has extra 0', () => {
    const a = makeLook({preset: 'faded', keep_tone: false});
    const b = makeLook({preset: 'cast', keep_tone: false});
    expect(lookLabel(a, differingSettings(a, b))).toEqual({presetKey: 'preset_faded', extra: 0});
    expect(lookLabel(b, a)).toEqual({presetKey: 'preset_cast', extra: 0});
  });

  test('same preset counts every differing non-preset setting', () => {
    const a = makeLook({preset: 'dark', strength: 100, clahe: false});
    const b = makeLook({preset: 'dark', strength: 70, clahe: true, advanced: {...NO_ADVANCED, lift: 0.8}});
    expect(lookLabel(a, b)).toEqual({presetKey: 'preset_dark', extra: 3});
    expect(lookLabel(b, differingSettings(a, b))).toEqual({presetKey: 'preset_dark', extra: 3});
  });

  test('identical looks have extra 0', () => {
    const a = makeLook({preset: 'bw'});
    expect(lookLabel(a, a)).toEqual({presetKey: 'preset_bw', extra: 0});
    expect(lookLabel(a, [])).toEqual({presetKey: 'preset_bw', extra: 0});
  });

  test('off or original look has null presetKey and extra 0', () => {
    const on = makeLook({preset: 'faded', clahe: true, strength: 80});
    const off = makeLook({enabled: false, preset: 'faded'});
    const diffs = differingSettings(off, on);

    expect(lookLabel(off, diffs)).toEqual({presetKey: null, extra: 0});
    expect(lookLabel(null, on)).toEqual({presetKey: null, extra: 0});
    expect(lookLabel(on, diffs)).toEqual({presetKey: 'preset_faded', extra: 0});
    expect(lookLabel(on, null)).toEqual({presetKey: 'preset_faded', extra: 0});
  });
});

describe('compareLabels', () => {
  test('toggling the tone after a pin leaves A (label and look) as pinned; +N shows on Now only', () => {
    const shown = makeLook({preset: 'faded', keep_tone: null});
    const pinned = pinLook('p1', 'g', frozenLook(shown));
    const state = (now: ColourSettings) => ({photoId: 'p1', geometry: 'g', shownKey: `p1:${now.keep_tone}`, rested: [], pinned});
    const before = compareLabels(leftSide('pinned', state(shown)).look, shown);
    const toned = {...shown, keep_tone: true};
    const left = leftSide('pinned', state(toned)).look;
    const after = compareLabels(left, toned);

    expect(left).toEqual({...shown, keep_tone: false});
    expect(after.leftLabel).toEqual(before.leftLabel);
    expect(after.leftLabel).toEqual({presetKey: 'preset_faded', extra: 0});
    expect(after.rightLabel).toEqual({presetKey: 'preset_faded', extra: 1});
    expect(after.diffs).toEqual([{key: 'keep_tone', from: false, to: true}]);
  });
});

describe('describeSettingDiff', () => {
  const flatKeys = (o: object, p = ''): Set<string> =>
    new Set(Object.entries(o).flatMap(([k, v]) => (typeof v === 'object' && v !== null ? [...flatKeys(v, `${p}${k}.`)] : [`${p}${k}`])));

  test('maps every SettingDiff variant to existing EN/TR message keys and formatted values', () => {
    const enKeys = flatKeys(en);
    const trKeys = flatKeys(tr);
    const samples: SettingDiff[] = [
      {key: 'enabled', from: false, to: true},
      {key: 'preset', from: 'faded', to: 'sepia'},
      {key: 'keep_tone', from: false, to: true},
      {key: 'clahe', from: false, to: true},
      {key: 'strength', from: 100, to: 75},
      ...ADVANCED_ORDER.map((key) => ({key, from: null, to: 1.2}) as SettingDiff),
    ];
    for (const diff of samples) {
      const row = describeSettingDiff(diff);
      expect(enKeys.has(row.labelKey)).toBe(true);
      expect(trKeys.has(row.labelKey)).toBe(true);
      if (row.from.kind === 'key') {
        expect(enKeys.has(row.from.key)).toBe(true);
        expect(trKeys.has(row.from.key)).toBe(true);
      }
      if (row.to.kind === 'key') {
        expect(enKeys.has(row.to.key)).toBe(true);
        expect(trKeys.has(row.to.key)).toBe(true);
      }
    }
    expect(describeSettingDiff({key: 'strength', from: 100, to: 70})).toEqual({
      key: 'strength',
      labelKey: 'compare.settingStrength',
      from: {kind: 'percent', value: 100},
      to: {kind: 'percent', value: 70},
    });
    expect(describeSettingDiff({key: 'black_pct', from: null, to: 1.5})).toEqual({
      key: 'black_pct',
      labelKey: 'restore.advanced.blackPoint',
      from: {kind: 'key', key: 'restore.advanced.automatic'},
      to: {kind: 'percent', value: 1.5},
    });
    expect(describeSettingDiff({key: 'gamma_r', from: 1.1, to: null})).toEqual({
      key: 'gamma_r',
      labelKey: 'restore.advanced.gammaR',
      from: {kind: 'number', value: 1.1},
      to: {kind: 'key', key: 'restore.advanced.automatic'},
    });
  });
});
