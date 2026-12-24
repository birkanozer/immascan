import {describe, expect, test} from 'bun:test';
import type {Album} from './albums';
import {type Agent, albumPreset, conditions, type Disc, discAlbum, type DiscFile, type DiscImport, type DiscPhotos, type Drive, discStatus, driveAction, fileState, filesPath, goodShare, holder, discsWithJob, listNotice, listState, pairAddress, photosBusy, photosState, pollMs, skippedDiscs, readShare, remainingTime, shown, sizeUnit, stripLabel} from './discs';

const disc = (over: Partial<Disc> = {}): Disc => ({
  id: 'd1',
  label: 'FOTO_2006',
  media: 'dvd',
  bytes: 1000,
  good_bytes: 0,
  bad_bytes: 0,
  state: 'new',
  last_error: null,
  last_read_at: null,
  strip: [],
  progress: null,
  image_bytes: 0,
  skipped_tracks: 0,
  counts: {photo: 0, video: 0, other: 0, damaged: 0, lost: 0},
  indexing: false,
  warnings: [],
  ...over,
});
const drive = (over: Partial<Drive> = {}): Drive => ({id: 'sr0', model: 'GP65', state: 'ready', disc_id: 'd1', error: null, ...over});
const agent = (over: Partial<Agent> = {}): Agent => ({id: 'a1', name: 'Desktop', online: true, outdated: false, builtin: false, last_seen: null, drives: [drive()], ...over});
const at = (bytes_per_s: number | null) => ({agent_id: 'a1', drive: 'sr0', pass: 1, lba: 0, bytes_per_s});

describe('remainingTime', () => {
  test('unsettled bytes over the speed', () => expect(remainingTime(disc({good_bytes: 300, bad_bytes: 100, progress: at(10)}))).toBe(60));
  test('null without a speed or while nothing reads', () => {
    expect(remainingTime(disc({progress: at(0)}))).toBeNull();
    expect(remainingTime(disc({progress: at(null)}))).toBeNull();
    expect(remainingTime(disc())).toBeNull();
  });
});

describe('shares', () => {
  test('one bad sector never rounds up to 100 %', () => expect(goodShare(disc({bytes: 4_700_000_000, good_bytes: 4_699_997_952}))).toBe(0.999));
  test('whole disc is 1, no size is 0', () => {
    expect(goodShare(disc({good_bytes: 1000}))).toBe(1);
    expect(goodShare(disc({bytes: 0}))).toBe(0);
  });
  test('a read counts given-up sectors as done', () => expect(readShare(disc({good_bytes: 900, bad_bytes: 100}))).toBe(1));
});

describe('stripLabel', () => {
  test('neighbouring bad cells are one area', () =>
    expect(stripLabel(disc({good_bytes: 996, bad_bytes: 4, strip: ['bad', 'bad', 'good', 'bad', 'unread', 'bad']}))).toEqual({read: 0.996, areas: 3}));
  test('bad bytes hidden behind an unread cell still count', () => expect(stripLabel(disc({bad_bytes: 1, strip: ['unread']})).areas).toBe(1));
  test('clean disc', () => expect(stripLabel(disc({good_bytes: 1000, strip: ['good', 'good']}))).toEqual({read: 1, areas: 0}));
});

describe('driveAction', () => {
  test('per disc state', () => {
    expect(driveAction(drive(), disc())).toBe('read');
    expect(driveAction(drive({state: 'reading'}), disc({state: 'reading'}))).toBe('stop');
    expect(driveAction(drive(), disc({state: 'waiting'}))).toBe('move'); // waiting for another drive
    expect(driveAction(drive({state: 'error'}), disc({state: 'waiting'}))).toBe('stop');
    expect(driveAction(drive(), disc({state: 'stopped', good_bytes: 500, bad_bytes: 10}))).toBe('resume');
    expect(driveAction(drive(), disc({state: 'stopped', good_bytes: 990, bad_bytes: 10}))).toBe('retry');
    expect(driveAction(drive(), disc({state: 'done', good_bytes: 990, bad_bytes: 10}))).toBe('retry');
    expect(driveAction(drive(), disc({state: 'done', good_bytes: 1000}))).toBe('none');
  });
  test('nothing without a readable disc', () => {
    expect(driveAction(drive({disc_id: null}), undefined)).toBe('none');
    for (const state of ['empty', 'loading', 'encrypted', 'unsupported', 'error'] as const) expect(driveAction(drive({state}), disc())).toBe('none');
  });
});

test('discStatus tells a damaged disc from a whole one', () => {
  expect(discStatus(disc({state: 'done', bad_bytes: 1}))).toBe('damaged');
  expect(discStatus(disc({state: 'done'}))).toBe('whole');
  expect(discStatus(disc({state: 'stopped', bad_bytes: 1}))).toBe('stopped');
});

test('holder skips computers that are away or need an update', () => {
  expect(holder([agent({online: false}), agent({outdated: true}), agent({id: 'a2'})], 'd1')?.agent.id).toBe('a2');
  expect(holder([agent()], 'other')).toBeNull();
});

test('pollMs: fast while a disc reads or is indexed', () => {
  const list = (d: Disc, agents: Agent[] = []) => ({agents, discs: [d], free_bytes: 0, images_bytes: 0});
  expect(pollMs(undefined)).toBe(5000);
  expect(pollMs(list(disc({state: 'done'})))).toBe(5000);
  expect(pollMs(list(disc({state: 'reading'})))).toBe(1000);
  expect(pollMs(list(disc({state: 'done', indexing: true})))).toBe(1000);
  expect(pollMs(list(disc({state: 'waiting'})))).toBe(5000);
  expect(pollMs(list(disc({state: 'waiting'}), [agent()]))).toBe(5000);
});

test("the server's own reader shows once it was seen", () => {
  expect(shown(agent({builtin: true, online: false}))).toBe(false);
  expect(shown(agent({builtin: true, online: false, last_seen: '2026-12-23T00:00:00Z'}))).toBe(true);
  expect(shown(agent({online: false}))).toBe(true);
});

test('listNotice: retry only helps where something is unread, unknown codes count as missing files', () => {
  const torn = {bytes: 1000, good_bytes: 900, bad_bytes: 100};
  expect(listNotice(disc(torn))).toEqual([]);
  expect(listNotice(disc({...torn, warnings: ['directory_unreadable', 'file_unreadable']}))).toEqual(['missing', 'retry']);
  expect(listNotice(disc({...torn, warnings: ['some_new_code']}))).toEqual(['missing', 'retry']);
  expect(listNotice(disc({good_bytes: 1000, warnings: ['directory_loop']}))).toEqual(['missing']);
  expect(listNotice(disc({...torn, warnings: ['limit_reached']}))).toEqual(['limit']);
  expect(listNotice(disc({...torn, warnings: ['file_unreadable', 'limit_reached']}))).toEqual(['missing', 'retry', 'limit']);
});

test('sizeUnit', () => {
  expect(sizeUnit(4_300_000_000)).toEqual({value: 4.3, unit: 'gigabyte'});
  expect(sizeUnit(650_000_000)).toEqual({value: 650, unit: 'megabyte'});
  expect(sizeUnit(0)).toEqual({value: 0, unit: 'byte'});
});

test('pairAddress: never localhost, https told apart', () => {
  const at = (url: string) => pairAddress(new URL(url) as unknown as Location, 'SERVER');
  expect(at('http://scans.lan:8470/en/')).toEqual({address: 'http://scans.lan:8470', loopback: false, https: false});
  expect(at('https://immascan.lan/en/')).toEqual({address: 'https://immascan.lan', loopback: false, https: true});
  for (const host of ['localhost', '127.0.0.1', '[::1]', 'app.localhost']) expect(at(`http://${host}:8470`)).toEqual({address: 'http://SERVER:8470', loopback: true, https: false});
  expect(at('http://localhost.lan').loopback).toBe(false);
});

test('filesPath leaves out what is not set', () => {
  expect(filesPath('d1', '', '')).toBe('/discs/d1/files');
  expect(filesPath('d1', 'photo', 'a b')).toBe('/discs/d1/files?kind=photo&cursor=a+b');
});

const imported = (over: Partial<DiscImport> = {}): DiscImport => ({
  job_id: 'j1',
  status: 'done',
  accept: true,
  album_id: 'default',
  total: 10,
  added: 10,
  copies: 0,
  completed: 0,
  held: 0,
  sideways: 0,
  failed: 0,
  error: null,
  ...over,
});
const photos = (over: Partial<DiscPhotos> = {}): DiscPhotos => ({
  checking: false,
  checked: 10,
  total: 10,
  new: 0,
  new_bytes: 0,
  known: 0,
  deleted: 0,
  lost: 0,
  failed: 0,
  new_partly: 0,
  new_carved: 0,
  finished: false,
  import: null,
  ...over,
});

describe('photosState', () => {
  test('checking: nothing else to say or to press', () => {
    const s = photosState(photos({checking: true, checked: 4, new: 3, known: 1, import: imported()}));
    expect(s).toMatchObject({checking: true, importing: false, offer: false, result: null, nothing: false});
    expect(photosBusy(photos({checking: true}))).toBe(true);
  });
  test('to import', () => {
    const s = photosState(photos({new: 6, new_partly: 2, new_carved: 1, known: 4}));
    expect(s).toMatchObject({checking: false, importing: false, offer: true, ready: true, whole: 3, result: null, nothing: false});
    expect(photosBusy(photos({new: 6}))).toBe(false);
    expect(photosBusy(undefined)).toBe(false);
  });
  test('only photos deleted before: an offer that starts with the checkbox', () => {
    expect(photosState(photos({deleted: 2, known: 8}))).toMatchObject({offer: true, ready: false, nothing: false});
    expect(photosState(photos({deleted: 2, known: 8}), true)).toMatchObject({offer: true, ready: true});
  });
  test('files whose check was cancelled are offered: the import checks them', () =>
    expect(photosState(photos({checked: 7, known: 7}))).toMatchObject({offer: true, ready: true, unchecked: 3, nothing: false}));
  test('importing: what was dealt with, `held` is part of `added`', () => {
    const run = imported({status: 'running', total: 20, added: 5, held: 2, copies: 1, completed: 1, failed: 1});
    expect(photosState(photos({new: 12, import: run}))).toMatchObject({checking: false, importing: true, done: 8, offer: false, result: null});
    expect(photosBusy(photos({import: run}))).toBe(true);
  });
  test('an import that waits for the check is both', () =>
    expect(photosState(photos({checking: true, import: imported({status: 'running', added: 0})}))).toMatchObject({checking: true, importing: true, offer: false}));
  test('done', () => {
    const run = imported();
    expect(photosState(photos({known: 10, import: run}))).toMatchObject({result: run, offer: false, nothing: false});
  });
  test('stopped or failed: the result, and the rest is offered', () => {
    for (const status of ['stopped', 'failed'] as const) {
      const run = imported({status, added: 0});
      expect(photosState(photos({new: 10, import: run}))).toMatchObject({result: run, offer: true, ready: true});
    }
  });
  test('a crashed file failed and can be tried again', () =>
    expect(photosState(photos({new: 1, known: 9, import: imported({added: 9, failed: 1})}))).toMatchObject({failed: 1, offer: true, ready: true}));
  test('files that failed in an earlier import or in the check still count', () => {
    expect(photosState(photos({failed: 2}))).toMatchObject({failed: 2, nothing: false});
    expect(photosState(photos({failed: 2, known: 8, import: imported({added: 3})})).failed).toBe(2);
  });
  test('a run that only looked for better copies and found none says nothing about itself', () =>
    expect(photosState(photos({known: 10, import: imported({total: 0, added: 0})}))).toMatchObject({result: null, nothing: true}));
  test('after another read: what was completed, and the photos that came back are offered', () => {
    const run = imported({total: 3, added: 0, completed: 3});
    expect(photosState(photos({new: 2, known: 8, import: run}))).toMatchObject({result: run, offer: true, ready: true});
    expect(photosState(photos({known: 10, import: run}))).toMatchObject({result: run, offer: false, nothing: false});
  });
  test('photos that may be sideways stay in sight after a run that did nothing', () => {
    const run = imported({total: 0, added: 0, sideways: 4});
    expect(photosState(photos({known: 10, import: run}))).toMatchObject({result: run, nothing: true});
  });
  test('nothing new on a disc never imported', () => expect(photosState(photos({known: 10}))).toMatchObject({nothing: true, offer: false, result: null}));
  test('the delete hint is the API\'s word alone', () => {
    expect(photosState(photos({known: 10, import: imported()})).finished).toBe(false);
    expect(photosState(photos({known: 10, finished: true}))).toMatchObject({finished: true, nothing: false});
  });
});

test('discAlbum: the name the API gives when it makes the albums itself', () => {
  expect(discAlbum(disc())).toBe('FOTO_2006');
  expect(discAlbum(disc({label: ` ${'x'.repeat(79)} yz`}))).toBe('x'.repeat(79));
  expect(discAlbum(disc({label: '  ', last_read_at: '2026-12-23T23:30:00Z'}))).toBe('Disc 2026-12-23');
  expect(discAlbum(disc({label: null, last_read_at: '2026-12-23T23:30:00Z'}))).toBe('Disc 2026-12-23');
});

test('albumPreset: the album that has the name already, else a new one', () => {
  const album = (id: string, name: string | null) => ({id, name}) as Album;
  expect(albumPreset([album('default', null), album('a', 'FOTO_2006')], 'FOTO_2006')).toBe('a');
  expect(albumPreset([album('default', null)], 'FOTO_2006')).toBe('');
  expect(albumPreset(undefined, 'FOTO_2006')).toBe('');
});

test('conditions: the chips above the files count them as the rows do', () => {
  expect(conditions(disc({counts: {photo: 30, video: 0, other: 1, damaged: 2, lost: 1}}))).toEqual({whole: 29, partly: 1, lost: 1});
  expect(conditions(disc({counts: {photo: 2, video: 1, other: 0, damaged: 0, lost: 0}}))).toEqual({whole: 3, partly: 0, lost: 0});
});

describe('fileState', () => {
  const file = (over: Partial<DiscFile> = {}): DiscFile => ({id: 'f', path: 'a.jpg', size: 100, mtime: null, kind: 'photo', damaged_bytes: 0, carved: false, import_error: null, ...over});
  test('condition', () => {
    expect(fileState(file())).toEqual({condition: 'whole', notes: []});
    expect(fileState(file({size: 0}))).toEqual({condition: 'whole', notes: []});
    expect(fileState(file({damaged_bytes: 40}))).toEqual({condition: 'partly', notes: []});
    expect(fileState(file({damaged_bytes: 100}))).toEqual({condition: 'lost', notes: ['lost']});
    expect(fileState(file({damaged_bytes: 100, kind: 'other'}))).toEqual({condition: 'lost', notes: []}); // no import to explain
  });
  test('found without a name, and why it was not taken in', () => {
    expect(fileState(file({carved: true, damaged_bytes: 1}))).toEqual({condition: 'partly', notes: ['carved']});
    expect(fileState(file({carved: true, import_error: 'crashed'})).notes).toEqual(['carved', 'crashed']);
    for (const code of ['unreadable', 'too_large', 'animated', 'trying', 'copy'] as const) expect(fileState(file({import_error: code})).notes).toEqual([code]);
    expect(fileState(file({import_error: 'some_new_code'})).notes).toEqual(['unreadable']);
  });
});

test('discsWithJob: open jobs only, of every disc kind or of one', () => {
  const job = (kind: string, status: string, disc_id: string) => ({id: disc_id, kind, status, progress: 0, error: null, created_at: '', payload: {disc_id}}) as Parameters<typeof discsWithJob>[0][number];
  const jobs = [job('disc_import', 'queued', 'a'), job('disc_import', 'running', 'b'), job('disc_import', 'done', 'c'), job('disc_hash', 'running', 'd'), job('photo_render', 'running', 'e')];
  expect([...discsWithJob(jobs, 'disc_import')]).toEqual(['a', 'b']);
  expect([...discsWithJob(jobs)]).toEqual(['a', 'b', 'd']);
});

describe('listState', () => {
  const row = (id: string, n: number, finished = false) => ({id, new: n, finished, image_bytes: 100});
  test('discs with new photos and finished ones', () =>
    expect(listState({discs: [row('a', 3), row('b', 0, true), row('c', 0), row('d', 5), row('e', 0, true)], new: 6}, new Set())).toEqual({
      pending: 2,
      startable: true,
      finished: ['b', 'e'],
      bytes: 200,
    }));
  test('nothing to start while every one of them is being imported', () => {
    expect(listState({discs: [row('a', 3)], new: 3}, new Set(['a']))).toMatchObject({pending: 1, startable: false});
    expect(listState({discs: [row('a', 3), row('b', 1)], new: 3}, new Set(['a'])).startable).toBe(true);
  });
});

test('skippedDiscs: a busy disc is no error, and one with nothing new is not worth a word', () => {
  const skipped = [
    {id: 'a', code: 'nothing_to_import'},
    {id: 'b', code: 'disc_importing'},
    {id: 'c', code: 'disc_importing'},
    {id: 'd', code: 'disc_busy'},
    {id: 'g', code: 'disc_busy'},
    {id: 'e', code: 'disk_full'},
    {id: 'f', code: 'disk_full'},
  ];
  // c and g are done meanwhile
  expect(skippedDiscs(skipped, new Set(['b', 'd']))).toEqual({busy: ['b', 'd'], failed: [{code: 'disk_full', ids: ['e', 'f']}]});
  expect(skippedDiscs(undefined, new Set())).toEqual({busy: [], failed: []});
});
