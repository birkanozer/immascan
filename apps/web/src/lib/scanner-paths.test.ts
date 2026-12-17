import {describe, expect, test} from 'bun:test';
import type {Scanner} from './scan';
import {ApiError} from './api';
import {deviceLabels, mergeCandidates, movedPath, pathLabelKey, scanNote} from './scanner-paths';

const sc = (id: string, model: string): Scanner => ({id, kind: 'sane', name: id, model, presets: {dpi: null, mode: null, auto_colour: null}, paths: []});

describe('pathLabelKey', () => {
  test('known code', () => expect(pathLabelKey('escl')).toBe('scanners.paths.escl'));
  test('unknown code', () => expect(pathLabelKey('ftp')).toBeNull());
  test('missing', () => expect(pathLabelKey(undefined)).toBeNull());
});

describe('mergeCandidates', () => {
  const all = [sc('a', 'EPSON L3350'), sc('b', 'Canon X'), sc('c', ' l3350 Series '), sc('d', '')];
  test('same model first, ignoring case, vendor word and "Series"', () =>
    expect(mergeCandidates(all[0] as Scanner, all).map((s) => s.id)).toEqual(['c', 'b', 'd']));
  test('a scanner is never its own candidate', () => expect(mergeCandidates(all[1] as Scanner, all).map((s) => s.id)).not.toContain('b'));
  test('an empty model matches nothing first', () => expect(mergeCandidates(all[3] as Scanner, all).map((s) => s.id)).toEqual(['a', 'b', 'c']));
});

describe('deviceLabels', () => {
  test('unique models stay as they are', () => expect(deviceLabels([{model: 'A'}, {model: 'B'}])).toEqual(['A', 'B']));
  test('a repeated model gets an ordinal', () => expect(deviceLabels([{model: 'A'}, {model: 'B'}, {model: 'A'}])).toEqual(['A (1)', 'B', 'A (2)']));
});

describe('scanNote', () => {
  const base = {path_label: 'escl', fallback_reason: 'scanner_unreachable', dpi: 600, resolution_used: 600};
  test('a fallback names both paths', () => expect(scanNote(base, 'epsonscan2_usb')).toEqual({used: 'escl', failed: 'epsonscan2_usb', dpi: null}));
  test('a different dpi is reported', () => expect(scanNote({...base, resolution_used: 300}, 'epsonscan2_usb')?.dpi).toBe(300));
  test('no fallback, no note', () => expect(scanNote({...base, fallback_reason: null}, 'sane')).toBeNull());
  test('the recorded failed path wins over today\'s preferred one', () => expect(scanNote({...base, failed_label: 'sane'}, 'epsonscan2_usb')?.failed).toBe('sane'));
  test('old results without path info, no note', () => expect(scanNote({dpi: 600}, 'sane')).toBeNull());
  test('unknown path label, no note', () => expect(scanNote({...base, path_label: 'x'}, 'sane')).toBeNull());
  test('unknown preferred path: only the used one', () => expect(scanNote(base, undefined)?.failed).toBeNull());
  test('no payload', () => expect(scanNote(undefined, 'sane')).toBeNull());
});

describe('movedPath', () => {
  const opts = {resolutions: [], modes: [], formats: []};
  test('from the options when another way answers', () => expect(movedPath({...opts, missing_path: 'p2'}, null)).toBe('p2'));
  test('from the 409 when every way failed', () => {
    expect(movedPath(undefined, new ApiError(409, 'scanner_device_missing', {missing_path: 'p2'}))).toBe('p2');
  });
  test('nothing to repair', () => {
    expect(movedPath(opts, null)).toBeUndefined();
    expect(movedPath(undefined, new ApiError(502, 'scanner_unreachable'))).toBeUndefined();
    expect(movedPath(undefined, new Error('x'))).toBeUndefined();
  });
});
