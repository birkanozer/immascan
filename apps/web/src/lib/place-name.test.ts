import {expect, test} from 'bun:test';
import {mapPlaceName} from './place-name';

test('a new pin is named by its coordinates', () => expect(mapPlaceName(undefined, 40.18, 29.06)).toBe('40.18000, 29.06000'));
test('a named place keeps its name when the pin moves', () =>
  expect(mapPlaceName('Bursa, Türkiye', 1, 2)).toBe('Bursa, Türkiye'));
test('a coordinate name follows the pin', () => expect(mapPlaceName('40.18000, 29.06000', -1.5, 2)).toBe('-1.50000, 2.00000'));
