import {describe, expect, test} from 'bun:test';
import {autoSplit, effectiveFormat} from './albums';
import {colourChoice, colourValue, importable, jobActive, lossyOnly, commonFile, fileFor, hasSupporting, lowDpi, newestDownloads, pickDpi, unsupportedBy, startDpi, startMode, startScanner, workerMissing} from './scan';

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
  test("the album's before the last used", () => expect(startScanner(['a', 'b', 'c'], '', 'b', 'c')).toBe('c'));
  test('the picked one before the album', () => expect(startScanner(['a', 'b', 'c'], 'a', 'b', 'c')).toBe('a'));
  test("a removed album scanner falls through", () => expect(startScanner(['a', 'b'], '', 'b', 'x')).toBe('b'));
});

describe('album presets before scanner presets', () => {
  test('album dpi first', () => expect(startDpi([300, 600, 1200], 1200, 300)).toBe(1200));
  test('album dpi not offered: the scanner preset', () => expect(startDpi([300, 600], 2400, 300)).toBe(300));
  test('neither: 600', () => expect(startDpi([300, 600], null, null)).toBe(600));
  test('album mode first', () => expect(startMode(['color', 'gray', 'lineart'], 'lineart', 'gray')).toBe('lineart'));
  test('album mode unset: the scanner preset', () => expect(startMode(['color', 'gray'], null, 'gray')).toBe('gray'));
  test('auto split: album over global', () => {
    expect(autoSplit(false, true)).toBe(false);
    expect(autoSplit(null, false)).toBe(false);
    expect(autoSplit(null, undefined)).toBe(true);
    expect(autoSplit(true, false)).toBe(true);
  });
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

describe('newestDownloads', () => {
  const e = (version: string, arch: string, kind: 'bundle' | 'core' | 'plugin' | 'source') => ({
    brand: 'epson', product: 'Epson Scan 2', name: `${kind}-${version}`, version, arch, kind,
    sha256: `${kind}${version}${arch}`, size: 1,
  });
  test('the newest bundle or source per arch, numeric order', () =>
    expect(
      newestDownloads([e('6.7.9.0', 'amd64', 'bundle'), e('6.7.10.0', 'amd64', 'bundle'), e('6.7.11.0', 'amd64', 'core'),
        e('6.7.9.0', 'arm64', 'source')]).map((x) => x.name),
    ).toEqual(['bundle-6.7.10.0', 'source-6.7.9.0']));
  test('nothing known', () => expect(newestDownloads([])).toEqual([]));
});

describe('model support', () => {
  const e = (version: string, arch: string) => ({
    brand: 'epson', product: 'Epson Scan 2', name: `${arch}-${version}`, version, arch, kind: 'bundle' as const,
    sha256: `${version}${arch}`, size: 1,
  });
  const list = [e('2.0', 'amd64'), e('1.0', 'amd64'), e('1.0', 'arm64')];
  test('the newest file of a release that supports the scanner', () =>
    expect(fileFor(list, 'amd64', ['1.0'])?.name).toBe('amd64-1.0')); // 2.0 lacks it
  test('none for this arch', () => expect(fileFor(list, 'arm64', ['2.0'])).toBeUndefined());
  test('one file for all lacking scanners, or none', () => {
    const sc = (releases: string[]) => ({name: 'x', usb: 'x', releases});
    expect(commonFile(list, 'amd64', [sc(['1.0']), sc(['1.0', '0.5'])])?.name).toBe('amd64-1.0');
    expect(commonFile(list, 'amd64', [sc(['1.0']), sc(['2.0'])])).toBeUndefined();
  });
  test('a supporting release is already added', () => {
    const f = (version: string, kind: string) => ({sha256: version + kind, name: 'f', version, arch: 'amd64', kind});
    expect(hasSupporting([f('1.0', 'core')], 'amd64', ['1.0'])).toBe(true);
    expect(hasSupporting([f('1.0', 'plugin')], 'amd64', ['1.0'])).toBe(false);
    expect(hasSupporting([f('2.0', 'bundle')], 'amd64', ['1.0'])).toBe(false);
  });
  test('a release warns only about scanners it is known not to support', () =>
    expect(unsupportedBy('1.0', [
      {name: 'A', usb: 'x', releases: ['2.0']},
      {name: 'B', usb: 'y', releases: ['1.0', '2.0']},
      {name: 'C', usb: null, releases: null},
      {name: 'D', usb: 'z', releases: []}, // a printer or a model newer than the list
    ])).toEqual(['A']));
});

test('effectiveFormat: the scan, else the album, else JPEG', () => {
  expect(effectiveFormat('png', 'tiff')).toBe('png');
  expect(effectiveFormat(null, 'tiff')).toBe('tiff');
  expect(effectiveFormat(null, null)).toBe('jpeg');
});
