import {describe, expect, test} from 'bun:test';
import {downloadBlock, nextPhotos, offerNext, readKept, targetValue, THIS_COMPUTER} from './photo-download';

const photos = (n: number) => Array.from({length: n}, (_, i) => ({id: `p${i}`, media: 'photo' as const}));
const video = {id: 'v', media: 'video' as const};

describe('targetValue', () => {
  test('empty while loading, then the first saved target, else this computer', () => {
    expect(targetValue('', null, true)).toBe('');
    expect(targetValue('', ['a', 'b'], false)).toBe('a');
    expect(targetValue('', [], false)).toBe(THIS_COMPUTER);
    expect(targetValue('', null, false)).toBe(THIS_COMPUTER);
  });
  test('keeps the choice; a deleted target falls back', () => {
    expect(targetValue('b', ['a', 'b'], false)).toBe('b');
    expect(targetValue(THIS_COMPUTER, ['a'], false)).toBe(THIS_COMPUTER);
    expect(targetValue('gone', ['a'], false)).toBe('a');
  });
});

describe('downloadBlock', () => {
  test('nothing, too many, a video', () => {
    expect(downloadBlock([])).toBe('none');
    expect(downloadBlock(photos(50))).toBeNull();
    expect(downloadBlock(photos(51))).toBe('tooMany');
    expect(downloadBlock([...photos(1), video])).toBe('video');
  });
});

describe('nextPhotos', () => {
  test('first 50 photos in list order, without videos and downloaded ones', () => {
    const list = [video, ...photos(120)];
    expect(nextPhotos(list, new Set())).toEqual(photos(50).map((p) => p.id));
    expect(nextPhotos(list, new Set(['p0', 'p2']))).toEqual(['p1', ...photos(52).slice(3).map((p) => p.id)]);
    expect(nextPhotos(photos(2), new Set(['p0', 'p1']))).toEqual([]);
  });
});

test('the next ones are offered for too many, a video, or after a download', () => {
  expect(offerNext(downloadBlock([...photos(200), video]), new Set())).toBe(true);
  expect(offerNext('tooMany', new Set())).toBe(true);
  expect(offerNext('none', new Set())).toBe(false);
  expect(offerNext(null, new Set())).toBe(false);
  expect(offerNext(null, new Set(['p0']))).toBe(true);
});

test('readKept takes its own shape only', () => {
  expect(readKept('{"job":"j","ids":["a"]}')).toEqual({job: 'j', ids: ['a']});
  for (const raw of [null, '', 'null', '019b0000-0000-7000', '{"job":"j"}', '[1]', '{']) expect(readKept(raw)).toBeNull();
});
