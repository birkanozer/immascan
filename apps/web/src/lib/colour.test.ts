import {expect, test} from 'bun:test';
import {type AutoPick, autoValue, liveDraft, type ColourAuto, clampStep, keepsTone, lutKey, NO_ADVANCED, pickInEffect, pickReason, pickSettings, sameAs, sameColour} from './colour';

const auto: ColourAuto = {black_pct: 0.5, white_pct: 99.5, balance: 100, paper: true, gamma: [1.1, 0.9, 1.2], l_black: 4.2, l_white: 96, clahe_clip: 1.5, lift: 0.62, fade: 0.2};

test('automatic values come from the matching field, gamma by channel', () => {
  expect(autoValue(auto, 'black_pct')).toBe(0.5);
  expect(autoValue(auto, 'gamma_g')).toBe(0.9);
  expect(autoValue(auto, 'gamma_b')).toBe(1.2);
  expect(autoValue(auto, 'l_white')).toBe(96);
  expect(autoValue(auto, 'lift')).toBe(0.62);
});

test('a shown automatic value is snapped into the range the API accepts', () => {
  expect(clampStep('gamma_r', 2.4)).toBe(1.6);
  expect(clampStep('gamma_r', 0.612)).toBe(0.6);
  expect(clampStep('l_black', 4.2)).toBe(4);
  expect(clampStep('white_pct', 99.53)).toBe(99.5);
  expect(clampStep('l_white', 30)).toBe(60);
  expect(clampStep('lift', 0.62)).toBe(0.6);
  expect(clampStep('lift', 0.3)).toBe(0.5);
});

test('same colour settings whatever the key order', () => {
  const a = {enabled: true, strength: 80, clahe: false, advanced: {...NO_ADVANCED, gamma_r: 1.2}, preset: 'faded' as const, keep_tone: null};
  const b = {keep_tone: null, preset: 'faded' as const, advanced: {...NO_ADVANCED, gamma_r: 1.2}, clahe: false, strength: 80, enabled: true};
  expect(sameColour(a, b)).toBe(true);
  expect(sameColour(a, {...b, strength: 70})).toBe(false);
  expect(sameColour(a, {...b, advanced: {...b.advanced, gamma_r: null}})).toBe(false);
  expect(sameColour(a, {...b, preset: 'bw'})).toBe(false);
  expect(sameColour({...a, preset: 'sepia'}, {...b, preset: 'sepia', keep_tone: true})).toBe(true); // sepia keeps it anyway
});

test('the colour table key ignores strength and CLAHE', () => {
  const a = {enabled: true, strength: 80, clahe: false, advanced: NO_ADVANCED, preset: 'faded' as const, keep_tone: null};
  expect(lutKey(a)).toBe(lutKey({...a, strength: 20, clahe: true}));
  expect(lutKey(a)).not.toBe(lutKey({...a, preset: 'dark'}));
  expect(lutKey(a)).not.toBe(lutKey({...a, keep_tone: true}));
  expect(lutKey({...a, preset: 'bw'})).not.toBe(lutKey({...a, preset: 'bw', keep_tone: false})); // the server resolves null
  expect(lutKey(a)).not.toBe(lutKey({...a, advanced: {...NO_ADVANCED, l_white: 80}}));
  expect(lutKey({...a, enabled: false})).toBe('off');
});

test("the tone is kept by the photo's choice, else only by Sepia", () => {
  expect(keepsTone({preset: 'sepia', keep_tone: null})).toBe(true);
  expect(keepsTone({preset: 'sepia', keep_tone: false})).toBe(false);
  expect(keepsTone({preset: 'dark', keep_tone: null})).toBe(false);
  expect(keepsTone({preset: 'faded', keep_tone: true})).toBe(true);
});

test('the reason names its message and rounds the measurements', () => {
  const pick: AutoPick = {preset: 'sepia', reason: 'toned', keep_tone: true, lightness: 61.24, white: 88.6, chroma: 13.4, hue_spread: 0.0213, variety: 3.1, tone: 13.06, tone_hue: 71.7, fade: 0.012};
  expect(pickReason(pick)).toEqual({key: 'reason_toned', values: {lightness: 61, white: 89, chroma: 13, tone: 13, hue: 72, spread: 0.02, fade: 0.01}});
  // the thresholds come from the API, as limit_<name>, beside the measured fade score
  expect(pickReason({...pick, limits: {sepia_tone: 6.5, fade: 0.09}}).values).toMatchObject({limit_sepia_tone: 6.5, limit_fade: 0.09, fade: 0.01});
});

const sepia: AutoPick = {preset: 'sepia', reason: 'toned', keep_tone: true, lightness: 60, white: 88, chroma: 13, hue_spread: 0, variety: 3, tone: 13, tone_hue: 70, fade: 0};
const fine: AutoPick = {...sepia, preset: null, reason: 'fine', keep_tone: false};

test('the pick stands for its preset applied, or off when nothing needed correcting', () => {
  expect(pickSettings(sepia, 'faded')).toEqual({enabled: true, preset: 'sepia', keep_tone: true});
  expect(pickSettings(fine, 'bw')).toEqual({enabled: false, preset: 'bw', keep_tone: null});
});

test('the pick is in effect until the user switches preset, tone or the switch', () => {
  expect(pickInEffect({enabled: true, preset: 'sepia', keep_tone: true}, sepia)).toBe(true);
  expect(pickInEffect({enabled: true, preset: 'sepia', keep_tone: null}, sepia)).toBe(true); // Sepia keeps it anyway
  expect(pickInEffect({enabled: true, preset: 'bw', keep_tone: null}, sepia)).toBe(false);
  expect(pickInEffect({enabled: true, preset: 'sepia', keep_tone: false}, sepia)).toBe(false);
  expect(pickInEffect({enabled: false, preset: 'sepia', keep_tone: true}, sepia)).toBe(false);
  expect(pickInEffect({enabled: false, preset: 'faded', keep_tone: null}, fine)).toBe(true);
  expect(pickInEffect({enabled: true, preset: 'faded', keep_tone: null}, fine)).toBe(false);
});

test('an unsaved Advanced draft is dropped by a preset or tone switch, never carried over', () => {
  const draft = {gen: 2, values: {lift: 0.7}};
  expect(liveDraft(draft, 2)).toEqual({lift: 0.7});
  expect(liveDraft(draft, 3)).toEqual({}); // switched meanwhile: nothing left to save
});

test('a preset is "same as" the first earlier preset in the strip that looks alike', () => {
  const alike = {faded: ['cast', 'dark'], cast: ['faded', 'dark'], dark: ['faded', 'cast'], bw: []} as const;
  const a = {faded: [...alike.faded], cast: [...alike.cast], dark: [...alike.dark], bw: []};
  expect(sameAs('faded', a)).toBeNull(); // first in the strip: the others name it
  expect(sameAs('cast', a)).toBe('faded');
  expect(sameAs('dark', a)).toBe('faded');
  expect(sameAs('bw', a)).toBeNull();
  expect(sameAs('cast', undefined)).toBeNull(); // not loaded yet
});
