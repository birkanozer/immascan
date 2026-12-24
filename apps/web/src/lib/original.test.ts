import {describe, expect, test} from 'bun:test';
import type {PhotoMeta} from './meta';
import {type Original, originalOffer, shownTime} from './original';

const FILE: Original = {name: 'IMG_1.JPG', disc_id: 'd', format: 'jpeg', taken_at: '2004-08-14T15:22:09', file_date: '2004-08-20', camera: 'Canon PowerShot A70', lat: null, lon: null, doubtful: false, hint: true, damaged: false, carved: false};
const photo = (original: Partial<Original> | null, over: Partial<PhotoMeta> = {}): PhotoMeta => ({
  id: 'p',
  date: {kind: 'none', from: null, to: null, text: null},
  place: null,
  description: null,
  date_missing: true,
  album_id: 'default',
  date_from_album: false,
  place_from_album: false,
  original: original && {...FILE, ...original},
  ...over,
});

describe('originalOffer', () => {
  test('the date of the camera', () =>
    expect(originalOffer(photo({}))).toEqual({source: 'camera', at: '2004-08-14T15:22:09', camera: 'Canon PowerShot A70', place: null, doubtful: false}));
  test('a doubtful one says so', () => expect(originalOffer(photo({doubtful: true}))?.doubtful).toBe(true));
  test('without one, the date the file has on the disc', () =>
    expect(originalOffer(photo({taken_at: null, camera: null}))).toEqual({source: 'file', at: '2004-08-20', camera: null, place: null, doubtful: false}));
  test('the place, until the user has decided on it: Apply leaves it out then', () => {
    expect(originalOffer(photo({lat: 41, lon: 29}))?.place).toEqual({lat: 41, lon: 29});
    expect(originalOffer(photo({lat: 41, lon: 29}, {place_settled: true}))?.place).toBeNull();
    expect(originalOffer(photo({taken_at: null, file_date: null, lat: 0, lon: 0}))).toMatchObject({source: null, at: null, place: {lat: 0, lon: 0}});
  });
  test('nothing for a scan, after Apply or Dismiss, or when the file says nothing', () => {
    expect(originalOffer(photo(null))).toBeNull();
    expect(originalOffer({...photo(null), original: undefined})).toBeNull();
    expect(originalOffer(photo({hint: false}))).toBeNull();
    expect(originalOffer(photo({taken_at: null, file_date: null}))).toBeNull();
  });
});

test('shownTime: the time on the camera, in no time zone', () => {
  expect(shownTime('2004-08-14T15:22:09', 'en')).toBe('14 Aug 2004, 15:22');
  expect(shownTime('2004-08-14T00:10:00', 'tr')).toBe('14 Ağu 2004 00:10');
  expect(shownTime('2004-08-20', 'en')).toBe('20 Aug 2004');
});
