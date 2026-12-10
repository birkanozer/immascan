import {describe, expect, test} from 'bun:test';
import {importable, jobActive, lossyOnly, lowDpi, pickDpi} from './scan';

describe('pickDpi', () => {
  test('600 when offered', () => expect(pickDpi([100, 300, 600, 1200])).toBe(600));
  test('closest below 600', () => expect(pickDpi([100, 200, 300, 1200])).toBe(300));
  test('lowest when all are above', () => expect(pickDpi([1200, 2400])).toBe(1200));
  test('none', () => expect(pickDpi([])).toBeUndefined());
});

describe('lossyOnly', () => {
  test('JPEG and PDF only', () => expect(lossyOnly(['image/jpeg', 'application/pdf'])).toBe(true));
  test('a lossless format is offered', () => expect(lossyOnly(['image/jpeg', 'image/tiff'])).toBe(false));
  test('unknown', () => expect(lossyOnly([])).toBe(false));
});

test('lowDpi', () => {
  expect(lowDpi([100, 300])).toBe(true);
  expect(lowDpi([100, 600])).toBe(false);
  expect(lowDpi([])).toBe(false);
});

test('importable by extension', () => {
  expect(['a.JPG', 'b.jpeg', 'c.png', 'd.tif', 'e.TIFF'].every(importable)).toBe(true);
  expect(['a.gif', 'b.pdf', 'jpg', 'c.png.exe'].some(importable)).toBe(false);
});

test('jobActive', () => {
  expect([jobActive('queued'), jobActive('running')]).toEqual([true, true]);
  expect([jobActive('done'), jobActive('failed')]).toEqual([false, false]);
});
