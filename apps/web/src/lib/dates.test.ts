import {describe, expect, test} from 'bun:test';
import {parseDate, previewDate} from './dates';

const p = (s: string) => parseDate(s);
const r = (kind: string, from: string, to: string) => expect.objectContaining({kind, from, to});

describe('parseDate', () => {
  test('empty is no date', () => {
    expect(p('')).toEqual({kind: 'none', from: null, to: null, text: null});
    expect(p('   ')?.kind).toBe('none');
  });
  test('unparseable is null', () => {
    expect(p('someday')).toBeNull();
    expect(p('31.02.1975')).toBeNull();
    expect(p('1975-13')).toBeNull();
    expect(p('1700')).toBeNull();
  });
  test('exact: ISO, day-first dotted/slashed, month names in EN and TR', () => {
    const want = r('exact', '1975-06-12', '1975-06-12');
    for (const s of ['1975-06-12', '12.06.1975', '12/6/1975', '12 June 1975', 'June 12, 1975', '12 Haziran 1975', '12 haz 1975'])
      expect(p(s)).toEqual(want);
  });
  test('month', () => {
    const want = r('month', '1976-02-01', '1976-02-29');
    for (const s of ['1976-02', '02.1976', '2/1976', 'February 1976', 'Feb 1976', 'Şubat 1976', 'ŞUBAT 1976'])
      expect(p(s)).toEqual(want);
  });
  test('Turkish dotted/dotless i fold', () => {
    expect(p('EYLÜL 1980')).toEqual(r('month', '1980-09-01', '1980-09-30'));
    expect(p('Kasım 1980')).toEqual(r('month', '1980-11-01', '1980-11-30'));
    expect(p('OCTOBER 1980')).toEqual(r('month', '1980-10-01', '1980-10-31'));
  });
  test('year', () => expect(p('1975')).toEqual(r('year', '1975-01-01', '1975-12-31')));
  test('circa is the range two years either side, text kept as typed', () => {
    const want = r('range', '1973-01-01', '1977-12-31');
    for (const s of ['circa 1975', 'Circa1975', 'c. 1975', 'ca. 1975', 'ca 1975', '~1975', 'yaklaşık 1975', '1975 civarı', '1975 CIVARI'])
      expect(p(s)).toEqual(want);
    expect(p('~1975')?.text).toBe('~1975');
    expect(p('circa 1801')).toBeNull(); // 1799 is out of range
  });
  test('season, winter belongs to the year it ends in', () => {
    expect(p('summer 1975')).toEqual(r('season', '1975-06-01', '1975-08-31'));
    expect(p('Yaz 1975')).toEqual(r('season', '1975-06-01', '1975-08-31'));
    expect(p('1975 spring')).toEqual(r('season', '1975-03-01', '1975-05-31'));
    expect(p('ilkbahar 1975')).toEqual(r('season', '1975-03-01', '1975-05-31'));
    expect(p('fall 1975')).toEqual(r('season', '1975-09-01', '1975-11-30'));
    expect(p('sonbahar 1975')).toEqual(r('season', '1975-09-01', '1975-11-30'));
    expect(p('winter 1976')).toEqual(r('season', '1975-12-01', '1976-02-29'));
    expect(p('kış 1976')).toEqual(r('season', '1975-12-01', '1976-02-29'));
    expect(p('1975 yazı')).toEqual(r('season', '1975-06-01', '1975-08-31'));
    expect(p('1976 kışı')).toEqual(r('season', '1975-12-01', '1976-02-29'));
    expect(p('1980 ilkbaharı')).toEqual(r('season', '1980-03-01', '1980-05-31'));
    expect(p('summeri 1975')).toBeNull();
  });
  test('decade', () => {
    const want = r('decade', '1970-01-01', '1979-12-31');
    for (const s of ['1970s', "1970's", "1970'ler", '1970ler', '70s', "70'ler", '70’ler', '1970’s']) expect(p(s)).toEqual(want);
    expect(p("1980'ler")).toEqual(r('decade', '1980-01-01', '1989-12-31'));
    expect(p('2010s')).toEqual(r('decade', '2010-01-01', '2019-12-31'));
    expect(p('1975s')).toBeNull();
  });
  test('range', () => {
    expect(p('1970-1975')).toEqual(r('range', '1970-01-01', '1975-12-31'));
    expect(p('1970 - 1975')).toEqual(r('range', '1970-01-01', '1975-12-31'));
    expect(p('1970 to 1975')).toEqual(r('range', '1970-01-01', '1975-12-31'));
    expect(p('1970 ile 1975')).toEqual(r('range', '1970-01-01', '1975-12-31'));
    expect(p('June 1975 – August 1975')).toEqual(r('range', '1975-06-01', '1975-08-31'));
    expect(p('1975-06-01 – 1975-06-15')).toEqual(r('range', '1975-06-01', '1975-06-15'));
    expect(p('1975-1970')).toBeNull();
  });
  test('keeps the typed text', () => {
    expect(p('  Yaz 1975 ')?.text).toBe('Yaz 1975');
  });
});

describe('previewDate', () => {
  test('exact and month use the locale month names', () => {
    expect(previewDate(p('1975-06-12')!, 'en')).toBe('12 June 1975');
    expect(previewDate(p('1975-06-12')!, 'tr')).toBe('12 Haziran 1975');
    expect(previewDate(p('1975-06')!, 'en')).toBe('June 1975');
  });
  test('year, season, decade, range, none', () => {
    expect(previewDate(p('1975')!, 'en')).toBe('1975');
    expect(previewDate(p('summer 1975')!, 'en')).toBe('Summer 1975');
    expect(previewDate(p('summer 1975')!, 'tr')).toBe('Yaz 1975');
    expect(previewDate(p('winter 1976')!, 'en')).toBe('Winter 1976');
    expect(previewDate(p('1970s')!, 'en')).toBe('1970s');
    expect(previewDate(p('1970s')!, 'tr')).toBe("1970'ler");
    for (const [decade, suffix] of [['1910', 'lar'], ['1930', 'lar'], ['1940', 'lar'], ['1960', 'lar'], ['1990', 'lar'], ['1920', 'ler'], ['1980', 'ler'], ['2000', 'ler']])
      expect(previewDate(p(`${decade}s`)!, 'tr')).toBe(`${decade}'${suffix}`);
    expect(previewDate(p('1970-1975')!, 'en')).toBe('1970 – 1975');
    expect(previewDate(p('June 1975 - August 1975')!, 'en')).toBe('June 1975 – August 1975');
    expect(previewDate(p('1975-06-01 - 1975-06-15')!, 'en')).toBe('1 June 1975 – 15 June 1975');
    expect(previewDate(p('')!, 'en')).toBe('');
  });
});
