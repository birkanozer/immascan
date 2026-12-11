import {describe, expect, test} from 'bun:test';
import {colourChoice, colourValue, importable, jobActive, lossyOnly, lowDpi, pickDpi, startDpi, startMode, startScanner, workerMissing} from './scan';

describe('scanner presets', () => {
  test('preset dpi when offered', () => expect(startDpi([300, 600, 1200], 1200)).toBe(1200));
  test('stale preset dpi falls back to 600', () => expect(startDpi([300, 600], 2400)).toBe(600));
  test('no preset dpi', () => expect(startDpi([300, 600], null)).toBe(600));
  test('preset mode when offered', () => expect(startMode(['color', 'gray'], 'gray')).toBe('gray'));
  test('stale preset mode falls back to colour', () => expect(startMode(['color', 'gray'], 'lineart')).toBe('color'));
  test('no colour mode', () => expect(startMode(['gray', 'lineart'], null)).toBe('gray'));
  test('colour choice round trip', () => {
    for (const v of [null, true, false]) expect(colourValue(colourChoice(v))).toBe(v);
  });
});

describe('startScanner', () => {
  test('the picked one', () => expect(startScanner(['a', 'b'], 'b', 'a')).toBe('b'));
  test('the last used', () => expect(startScanner(['a', 'b'], '', 'b')).toBe('b'));
  test('a removed last one falls back to the first', () => expect(startScanner(['a', 'b'], '', 'x')).toBe('a'));
  test('none', () => expect(startScanner([], '', null)).toBe(''));
});

describe('pickDpi', () => {
  test('600 when offered', () => expect(pickDpi([100, 300, 600, 1200])).toBe(600));
  test('closest below 600', () => expect(pickDpi([100, 200, 300, 1200])).toBe(300));
  test('lowest when all are above', () => expect(pickDpi([1200, 2400])).toBe(1200));
  test('none', () => expect(pickDpi([])).toBeUndefined());
});

describe('workerMissing', () => {
  const queued = (kind: string) => ({kind, status: 'queued' as const});
  test('heavy job waits, worker down', () => expect(workerMissing('down', [queued('export')])).toBe(true));
  test('worker up', () => expect(workerMissing('up', [queued('export')])).toBe(false));
  test('no worker configured', () => expect(workerMissing(null, [queued('export')])).toBe(false));
  test('only a scan waits', () => expect(workerMissing('down', [queued('scan')])).toBe(false));
  test('running, not waiting', () =>
    expect(workerMissing('down', [{kind: 'export', status: 'running'}])).toBe(false));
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
