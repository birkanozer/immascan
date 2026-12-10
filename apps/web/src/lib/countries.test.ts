import {expect, test} from 'bun:test';
import {countryList, nameAfterPick} from './countries';

test('every country has a named, well-formed box', () => {
  const list = countryList('en');
  expect(list.length).toBeGreaterThan(200);
  for (const {bbox: [w, s, e, n]} of list) {
    expect(w).toBeLessThan(e);
    expect(s).toBeLessThan(n);
    expect(Math.min(w, e)).toBeGreaterThanOrEqual(-180);
    expect(Math.max(w, e)).toBeLessThanOrEqual(180);
    expect(e - w).toBeLessThanOrEqual(180);
  }
  expect(countryList('tr').find((c) => c.code === 'DE')?.name).toBe('Almanya');
});

test('picking a country names the region, unless the user typed a name since the last pick', () => {
  expect(nameAfterPick('', false, 'Germany')).toBe('Germany');
  expect(nameAfterPick('Germany', false, 'Almanya')).toBe('Almanya'); // a second pick replaces the first
  expect(nameAfterPick('My trip', true, 'Germany')).toBe('My trip');
});
