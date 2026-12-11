import {expect, test} from 'bun:test';
import {autoValue, type ColourAuto, clampStep, lutKey, NO_ADVANCED, sameColour} from './colour';

const auto: ColourAuto = {black_pct: 0.5, white_pct: 99.5, balance: 100, paper: true, gamma: [1.1, 0.9, 1.2], l_black: 4.2, l_white: 96, clahe_clip: 1.5, fade: 0.2};

test('automatic values come from the matching field, gamma by channel', () => {
  expect(autoValue(auto, 'black_pct')).toBe(0.5);
  expect(autoValue(auto, 'gamma_g')).toBe(0.9);
  expect(autoValue(auto, 'gamma_b')).toBe(1.2);
  expect(autoValue(auto, 'l_white')).toBe(96);
});

test('a shown automatic value is snapped into the range the API accepts', () => {
  expect(clampStep('gamma_r', 2.4)).toBe(1.6);
  expect(clampStep('gamma_r', 0.612)).toBe(0.6);
  expect(clampStep('l_black', 4.2)).toBe(4);
  expect(clampStep('white_pct', 99.53)).toBe(99.5);
  expect(clampStep('l_white', 30)).toBe(60);
});

test('same colour settings whatever the key order', () => {
  const a = {enabled: true, strength: 80, clahe: false, advanced: {...NO_ADVANCED, gamma_r: 1.2}};
  const b = {advanced: {...NO_ADVANCED, gamma_r: 1.2}, clahe: false, strength: 80, enabled: true};
  expect(sameColour(a, b)).toBe(true);
  expect(sameColour(a, {...b, strength: 70})).toBe(false);
  expect(sameColour(a, {...b, advanced: {...b.advanced, gamma_r: null}})).toBe(false);
});

test('the colour table key ignores strength and CLAHE', () => {
  const a = {enabled: true, strength: 80, clahe: false, advanced: NO_ADVANCED};
  expect(lutKey(a)).toBe(lutKey({...a, strength: 20, clahe: true}));
  expect(lutKey(a)).not.toBe(lutKey({...a, advanced: {...NO_ADVANCED, l_white: 80}}));
  expect(lutKey({...a, enabled: false})).toBe('off');
});
