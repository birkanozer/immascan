import {describe, expect, test} from 'bun:test';
import {clampBbox, pickSource, type Region, regionStyle} from './map-style';

const region = (id: string, bbox: Region['bbox']): Region => ({id, name: id, bbox, bytes: 1, downloaded_at: ''});
const tr = region('tr', [26, 36, 45, 42]);
const de = region('de', [6, 47, 15, 55]);

describe('pickSource', () => {
  test('online wins when enabled', () => expect(pickSource(true, [tr], null)).toEqual({kind: 'online'}));
  test('offline uses the region around the point', () => {
    expect(pickSource(false, [tr, de], {lat: 50, lon: 10})).toEqual({kind: 'region', region: de});
  });
  test('offline without a match falls back to the newest region', () => {
    expect(pickSource(false, [tr, de], {lat: 0, lon: 0})).toEqual({kind: 'region', region: de});
    expect(pickSource(false, [tr, de], null)).toEqual({kind: 'region', region: de});
  });
  test('offline without regions has no map', () => expect(pickSource(false, [], null)).toBeNull());
});

describe('regionStyle', () => {
  const style = regionStyle(tr, 'http://host');
  test('points at the served archive', () => {
    expect(style.sources.protomaps).toMatchObject({type: 'vector', url: 'pmtiles://http://host/tiles/tr.pmtiles'});
  });
  test('has drawable layers but needs no glyphs', () => {
    expect(style.layers.length).toBeGreaterThan(10);
    expect(style.layers.some((l) => l.type === 'symbol')).toBe(false);
    expect(style.glyphs).toBeUndefined();
  });
});

test('the visible area is clamped to what the API accepts', () => {
  expect(clampBbox([-250, -89, 250, 89.9])).toEqual([-180, -85.0511, 180, 85.0511]);
  expect(clampBbox([26.1, 36.2, 44.4, 41.9])).toEqual([26.1, 36.2, 44.4, 41.9]);
});
