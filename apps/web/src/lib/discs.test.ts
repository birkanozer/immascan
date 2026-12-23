import {describe, expect, test} from 'bun:test';
import {type Agent, type Disc, type Drive, discStatus, driveAction, filesPath, goodShare, holder, listNotice, pairAddress, pollMs, readShare, remainingTime, shown, sizeUnit, stripLabel} from './discs';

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
  counts: {photo: 0, video: 0, other: 0, damaged: 0},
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
