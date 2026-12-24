import {describe, expect, test} from 'bun:test';
import {isBatchSelection, nextPhotoAfterReady, nextSelection, resolveFilmstripClick, reviewPollMs} from './selection';
import type {Video} from './video';

const IDS = ['a', 'b', 'c', 'd', 'e'];

describe('nextSelection', () => {
  test('plain click selects only the clicked id', () => {
    expect(nextSelection(['a', 'b'], IDS, 'd', {shift: false, ctrl: false}, 'a')).toEqual(['d']);
    expect(nextSelection([], IDS, 'c', {shift: false, ctrl: false}, null)).toEqual(['c']);
  });

  test('ctrl toggles one id in or out', () => {
    expect(nextSelection(['a'], IDS, 'c', {shift: false, ctrl: true}, 'a')).toEqual(['a', 'c']);
    expect(nextSelection(['a', 'c'], IDS, 'a', {shift: false, ctrl: true}, 'c')).toEqual(['c']);
    expect(nextSelection(['c'], IDS, 'c', {shift: false, ctrl: true}, 'c')).toEqual([]);
  });

  test('ctrl preserves ids order when adding earlier id', () => {
    expect(nextSelection(['d'], IDS, 'b', {shift: false, ctrl: true}, 'd')).toEqual(['b', 'd']);
  });

  test('shift selects the range from anchor to clicked in ids order', () => {
    expect(nextSelection(['b'], IDS, 'd', {shift: true, ctrl: false}, 'b')).toEqual(['b', 'c', 'd']);
    // reverse direction still returns ids order
    expect(nextSelection(['d'], IDS, 'b', {shift: true, ctrl: false}, 'd')).toEqual(['b', 'c', 'd']);
    // single item range when anchor === clicked
    expect(nextSelection(['a', 'b'], IDS, 'c', {shift: true, ctrl: false}, 'c')).toEqual(['c']);
  });

  test('shift with no anchor falls back to clicked', () => {
    expect(nextSelection([], IDS, 'c', {shift: true, ctrl: false}, null)).toEqual(['c']);
    expect(nextSelection(['a'], IDS, 'c', {shift: true, ctrl: false}, 'missing')).toEqual(['c']);
  });

  test('ctrl+shift adds range to existing selection in ids order', () => {
    expect(nextSelection(['a'], IDS, 'e', {shift: true, ctrl: true}, 'c')).toEqual(['a', 'c', 'd', 'e']);
  });
});

describe('nextPhotoAfterReady', () => {
  test('advances to the next remaining photo when current is removed', () => {
    expect(nextPhotoAfterReady(['a', 'b', 'c'], ['a'], 'a')).toBe('b');
    expect(nextPhotoAfterReady(['a', 'b', 'c'], ['b'], 'b')).toBe('c');
  });

  test('clamps to the previous remaining photo when removing the tail', () => {
    expect(nextPhotoAfterReady(['a', 'b', 'c'], ['c'], 'c')).toBe('b');
  });

  test('keeps the current photo when it was not removed by a batch', () => {
    expect(nextPhotoAfterReady(['a', 'b', 'c', 'd'], ['a', 'b'], 'c')).toBe('c');
    expect(nextPhotoAfterReady(['a', 'b', 'c', 'd'], ['d'], 'b')).toBe('b');
  });

  test('advances cleanly when current is part of a removed batch', () => {
    expect(nextPhotoAfterReady(['a', 'b', 'c', 'd'], ['a', 'b'], 'a')).toBe('c');
    expect(nextPhotoAfterReady(['a', 'b', 'c', 'd'], ['c', 'd'], 'c')).toBe('b');
  });

  test('returns null when marking the last photo or all photos ready', () => {
    expect(nextPhotoAfterReady(['a'], ['a'], 'a')).toBeNull();
    expect(nextPhotoAfterReady(['a', 'b'], ['a', 'b'], 'a')).toBeNull();
  });
});

describe('isBatchSelection', () => {
  test('is false when selection is empty', () => {
    expect(isBatchSelection([])).toBe(false);
  });

  test('treats a single selected photo (phone select mode) and multiple photos as batch', () => {
    expect(isBatchSelection(['b'])).toBe(true);
    expect(isBatchSelection(['a', 'c'])).toBe(true);
  });
});

describe('resolveFilmstripClick', () => {
  test('select mode toggles single and multiple photos in selection', () => {
    expect(
      resolveFilmstripClick({
        ids: IDS,
        current: 'a',
        selected: [],
        clicked: 'c',
        mods: {shift: false, ctrl: false},
        anchor: null,
        selectMode: true,
      }),
    ).toEqual({kind: 'select', ids: ['c'], anchor: 'c'});

    expect(
      resolveFilmstripClick({
        ids: IDS,
        current: 'a',
        selected: ['c'],
        clicked: 'c',
        mods: {shift: false, ctrl: false},
        anchor: 'c',
        selectMode: true,
      }),
    ).toEqual({kind: 'select', ids: [], anchor: 'c'});
  });

  test('desktop ctrl-click below 2 exits selection back to the remaining photo', () => {
    expect(
      resolveFilmstripClick({
        ids: IDS,
        current: 'a',
        selected: ['a', 'c'],
        clicked: 'a',
        mods: {shift: false, ctrl: true},
        anchor: 'c',
        selectMode: false,
      }),
    ).toEqual({kind: 'open', id: 'c', anchor: 'c'});
  });

  test('desktop plain click opens clicked photo or clears selection on current', () => {
    expect(
      resolveFilmstripClick({
        ids: IDS,
        current: 'a',
        selected: ['a', 'b'],
        clicked: 'd',
        mods: {shift: false, ctrl: false},
        anchor: 'a',
        selectMode: false,
      }),
    ).toEqual({kind: 'open', id: 'd', anchor: 'd'});

    expect(
      resolveFilmstripClick({
        ids: IDS,
        current: 'a',
        selected: ['a', 'b'],
        clicked: 'a',
        mods: {shift: false, ctrl: false},
        anchor: 'b',
        selectMode: false,
      }),
    ).toEqual({kind: 'select', ids: [], anchor: 'a'});
  });
});

describe('reviewPollMs', () => {
  const pending = [{rendered: false, dust: {enabled: false, mask: false}}];
  const done = [{rendered: true, dust: {enabled: true, mask: true}}];
  test('polls each second while a render or mask is pending, within the window', () => {
    expect(reviewPollMs(pending, false, 0, 600_000)).toBe(1000);
    expect(reviewPollMs([{rendered: true, dust: {enabled: true, mask: false}}], false, 0, 600_000)).toBe(1000);
    expect(reviewPollMs(done, false, 0, 600_000)).toBe(false);
    expect(reviewPollMs([{...done[0], printed_pending: true}], false, 0, 600_000)).toBe(1000);
    const video = {...done[0], video: {scan: 'running'} as Video};
    expect(reviewPollMs([video], false, 0, 600_000)).toBe(10_000); // minutes, not seconds
    expect(reviewPollMs([video, ...pending], false, 0, 600_000)).toBe(1000);
    expect(reviewPollMs([video], false, 600_000, 600_000)).toBe(false);
    expect(reviewPollMs(pending, false, 600_000, 600_000)).toBe(false);
    expect(reviewPollMs(undefined, false, 0, 600_000)).toBe(false);
  });
  test('slows down with the list size: one request a second on average', () => {
    const many = (n: number) => [...pending, ...Array.from({length: n - 1}, () => done[0])];
    expect(reviewPollMs(many(500), false, 0, 600_000)).toBe(1000);
    expect(reviewPollMs(many(501), false, 0, 600_000)).toBe(2000);
    expect(reviewPollMs(many(2000), false, 0, 600_000)).toBe(4000);
  });
  test('never while a rotation is saving', () => {
    expect(reviewPollMs(pending, true, 0, 600_000)).toBe(false);
  });
});
