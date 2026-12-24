import {describe, expect, test} from 'bun:test';
import {mergeTurned, photosPath} from './review';

test('photosPath: the photos of one view, of one disc, or those of it that may be sideways', () => {
  expect(photosPath('review', null, false)).toBe('/photos?status=review');
  expect(photosPath('ready', 'd 1', false)).toBe('/photos?status=ready&disc=d%201');
  expect(photosPath('review', 'd', true)).toBe('/photos?status=review&disc=d&unsure=true');
  expect(photosPath('review', null, true)).toBe('/photos?status=review&unsure=true');
});

describe('mergeTurned', () => {
  const p = (id: string, rendered = true) => ({id, rendered, dust: {enabled: false, mask: false}});
  test('a photo the user turned is no longer unsure but stays in the list, in its place', async () => {
    const asked: string[] = [];
    const load = async (id: string) => (asked.push(id), p(id));
    expect((await mergeTurned([p('b')], [p('a', false), p('b'), p('c')], load)).map((x) => [x.id, x.rendered])).toEqual([['a', true], ['b', true], ['c', true]]);
    expect(asked).toEqual(['a']); // a finished one does not change by itself
  });
  test('the first load has nothing to keep; one that is gone goes', async () => {
    const gone = async () => null;
    expect(await mergeTurned([p('a')], undefined, gone)).toEqual([p('a')]);
    expect(await mergeTurned([], [p('a', false)], gone)).toEqual([]);
  });
});
