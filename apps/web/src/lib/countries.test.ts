import {expect, test} from 'bun:test';
import {byLabel, countryList, countryOf, nameAfterPick, roundBox} from './countries';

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

test('the picked country stays shown while the corners are its box, and goes when they change', () => {
  const list = countryList('en');
  const de = list.find((c) => c.code === 'DE');
  if (!de) throw new Error('no DE');
  expect(countryOf(list, roundBox(de.bbox))).toBe('DE'); // what the corner fields hold after a pick
  expect(countryOf(list, ['', '', '', ''])).toBe('');
  expect(countryOf(list, ['5', ...roundBox(de.bbox).slice(1)])).toBe(''); // a corner edited by hand
});

test('pack ids are ordered by the shown name, by the locale\'s rules', () => {
  const names: Record<string, string> = {a: 'Işın', b: 'İran', c: 'Cities over 15000'};
  const ids = ['b', 'c', 'a'];
  expect(byLabel(ids, (id) => names[id] as string, 'tr')).toEqual(['c', 'a', 'b']); // Turkish: dotless ı before İ
  expect(byLabel(ids, (id) => names[id] as string, 'en')).toEqual(['c', 'b', 'a']);
});
