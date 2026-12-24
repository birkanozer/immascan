import {describe, expect, test} from 'bun:test';
import type {PhotoMeta, PhotoPlace} from './meta';
import {parseCoordPair, revertPatches, runStarSave, snapshot} from './undo-meta';

const placeA: PhotoPlace = {name: 'Bursa, Turkey', lat: 40.18, lon: 29.06, place_id: null};
const placeB: PhotoPlace = {name: 'Kadıköy, İstanbul', lat: 40.99, lon: 29.03, place_id: 'fav-1'};
const placeC: PhotoPlace = {name: 'İzmir, Turkey', lat: 38.42, lon: 27.14, place_id: null};

function makePhoto(id: string, overrides: Partial<PhotoMeta> = {}): PhotoMeta {
  return {
    id,
    date: {kind: 'none', from: null, to: null, text: null},
    place: null,
    description: null,
    date_missing: true,
    album_id: 'default',
    date_from_album: false,
    place_from_album: false,
    ...overrides,
  };
}

describe('snapshot and revertPatches', () => {
  test('reverts three photos with differing places back to each own place (Review Focus 2)', () => {
    const photos = [
      makePhoto('p1', {place: placeA}),
      makePhoto('p2', {place: placeB}),
      makePhoto('p3', {place: placeC}),
    ];
    const snap = snapshot(photos, 'place');
    expect(revertPatches(snap)).toEqual([
      {id: 'p1', patch: {place: placeA}},
      {id: 'p2', patch: {place: placeB}},
      {id: 'p3', patch: {place: placeC}},
    ]);
  });

  test('reverts a photo with no place to {place: null}', () => {
    const photos = [makePhoto('p1', {place: null}), makePhoto('p2', {place: placeA})];
    const snap = snapshot(photos, 'place');
    expect(revertPatches(snap)).toEqual([
      {id: 'p1', patch: {place: null}},
      {id: 'p2', patch: {place: placeA}},
    ]);
  });

  test('snapshots and reverts dates including empty dates', () => {
    const d1 = {kind: 'year' as const, from: '1975-01-01', to: '1975-12-31', text: '1975'};
    const photos = [makePhoto('p1', {date: d1, date_missing: false}), makePhoto('p2')];
    const snap = snapshot(photos, 'date');
    expect(revertPatches(snap)).toEqual([
      {id: 'p1', patch: {date: d1}},
      {id: 'p2', patch: {date: {kind: 'none', from: null, to: null, text: null}}},
    ]);
  });

  test('snapshots and reverts descriptions, mapping null to empty string to clear', () => {
    const photos = [makePhoto('p1', {description: 'At the beach'}), makePhoto('p2', {description: null})];
    const snap = snapshot(photos, 'description');
    expect(revertPatches(snap)).toEqual([
      {id: 'p1', patch: {description: 'At the beach'}},
      {id: 'p2', patch: {description: ''}},
    ]);
  });

  test('clones snapshot values so later mutations cannot corrupt Undo', () => {
    const mutablePlace: PhotoPlace = {name: 'Bursa', lat: 40.18, lon: 29.06, place_id: null};
    const snap = snapshot([makePhoto('p1', {place: mutablePlace})], 'place');
    mutablePlace.name = 'Changed';
    expect(revertPatches(snap)[0].patch.place?.name).toBe('Bursa');
  });

  test('snapshots album-inherited date and place so Undo restores inheritance instead of own values (L1)', () => {
    const d1 = {kind: 'year' as const, from: '1980-01-01', to: '1980-12-31', text: '1980'};
    const inherited = makePhoto('p1', {
      album_id: 'alb-1',
      date: d1,
      date_missing: false,
      date_from_album: true,
      place: placeA,
      place_from_album: true,
    });
    const own = makePhoto('p2', {
      album_id: 'alb-1',
      date: d1,
      date_missing: false,
      date_from_album: false,
      place: placeB,
      place_from_album: false,
    });
    const empty = makePhoto('p3');

    expect(revertPatches(snapshot([inherited, own, empty], 'date'))).toEqual([
      {id: 'p1', patch: {date: null, date_from_album: true}},
      {id: 'p2', patch: {date: d1}},
      {id: 'p3', patch: {date: {kind: 'none', from: null, to: null, text: null}}},
    ]);

    expect(revertPatches(snapshot([inherited, own, empty], 'place'))).toEqual([
      {id: 'p1', patch: {place: null, place_from_album: true}},
      {id: 'p2', patch: {place: placeB}},
      {id: 'p3', patch: {place: null}},
    ]);
  });
});

describe('Undo of a disc photo', () => {
  test('sends back whether the user had decided on what the file says, for the field only', () => {
    const photos = [
      {...makePhoto('p1'), date_settled: true, place_settled: false},
      {...makePhoto('p2', {place: placeA, place_from_album: true}), date_settled: false, place_settled: true},
    ];
    expect(revertPatches(snapshot(photos, 'place'))).toEqual([
      {id: 'p1', patch: {place: null, place_settled: false}},
      {id: 'p2', patch: {place: null, place_from_album: true, place_settled: true}},
    ]);
    expect(revertPatches(snapshot(photos, 'date')).map((r) => r.patch.date_settled)).toEqual([true, false]);
    expect(revertPatches(snapshot(photos, 'description'))[0].patch).toEqual({description: ''});
  });

  test("the undo of the hint's Apply or Dismiss brings back date, place and the hint", () => {
    const photos = [
      {...makePhoto('p1'), date_settled: false, place_settled: true, hint_open: true},
      {...makePhoto('p2', {place: placeA, date_from_album: true}), date_settled: false, place_settled: false, hint_open: false},
    ];
    const none = {kind: 'none' as const, from: null, to: null, text: null};
    expect(revertPatches(snapshot(photos, 'original'))).toEqual([
      {id: 'p1', patch: {date: none, place: null, date_settled: false, place_settled: true, hint_open: true}},
      {
        id: 'p2',
        patch: {date: null, date_from_album: true, place: placeA, date_settled: false, place_settled: false, hint_open: false},
      },
    ]);
  });
});

describe('parseCoordPair and runStarSave', () => {
  test('parses valid, empty, and invalid coordinate pairs', () => {
    expect(parseCoordPair('', '')).toEqual({kind: 'empty'});
    expect(parseCoordPair('40.18', '29.06')).toEqual({kind: 'valid', lat: 40.18, lon: 29.06});
    expect(parseCoordPair('95', '29')).toEqual({kind: 'invalid', field: 'lat'});
    expect(parseCoordPair('40', '200')).toEqual({kind: 'invalid', field: 'lon'});
    expect(parseCoordPair('40', '')).toEqual({kind: 'invalid', field: 'lon'});
  });

  test('starring a favourite captures photo ids at click time', async () => {
    let resolvePost!: (fav: {id: string}) => void;
    const picked: {place: PhotoPlace; ids: string[]}[] = [];
    const currentIds = ['photoA'];

    const starPromise = runStarSave({
      place: placeA,
      targetIds: [...currentIds],
      createFavourite: () =>
        new Promise<{id: string}>((resolve) => {
          resolvePost = resolve;
        }),
      onPick: (place, ids) => {
        picked.push({place, ids});
      },
    });

    currentIds.splice(0, currentIds.length, 'photoB');
    resolvePost({id: 'fav-new'});
    expect(await starPromise).toBe(true);
    expect(picked).toEqual([{place: {...placeA, place_id: 'fav-new'}, ids: ['photoA']}]);
  });
});
