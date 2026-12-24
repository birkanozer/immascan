import {describe, expect, test} from 'bun:test';
import {clock, faceSearch, looking, spoken, type Video, videoKind, videoNotes, withLength} from './video';

const base: Video = {
  duration_ms: 754_000, width: 768, height: 576, container: 'mpeg', codec: 'mpeg2video', playable: false, strip: true,
  export_as: 'mp4', subtitles: false, scan: 'done', progress: 1, scan_error: null, faces: true,
}; // prettier-ignore

describe('lengths', () => {
  test('a clock as players show it', () => {
    expect(clock(754_000)).toBe('12:34');
    expect(clock(6_400)).toBe('0:06');
    expect(clock(0)).toBe('0:00');
    expect(clock(3_723_000)).toBe('1:02:03');
    expect(clock(192_000, true)).toBe('0:03:12'); // "first at 3:12" would read as a time of day
  });
  test('words: hours and minutes, seconds only below a minute, never "0 min"', () => {
    expect(spoken(3_723_000, 'en')).toBe('1 hr 2 min');
    expect(spoken(3_723_000, 'tr')).toBe('1 sa. 2 dk.');
    expect(spoken(754_000, 'en', 'long')).toBe('13 minutes');
    expect(spoken(754_000, 'tr', 'long')).toBe('13 dakika');
    expect(spoken(6_400, 'en')).toBe('6 sec');
    expect(spoken(200, 'en')).toBe('1 sec');
    expect(spoken(59_700, 'en')).toBe('1 min');
    expect(spoken(3_599_000, 'en')).toBe('1 hr');
    expect(spoken(7_200_000, 'en', 'long')).toBe('2 hours');
  });
});

test('the name of a video for screen readers has its length once it is known', () => {
  expect(withLength('Video 3', base, 'en')).toBe('Video 3, 13 minutes');
  expect(withLength('3. video', {...base, duration_ms: null}, 'tr')).toBe('3. video');
});

test('what kind of video it is comes from the name the file had, the demuxer only tells DVD and Video CD apart', () => {
  expect(videoKind(base, 'VIDEO_TS/VTS_01_1.VOB')).toBe('dvd');
  expect(videoKind(base, 'AVSEQ01.DAT')).toBe('vcd');
  expect(videoKind(base, 'track_02.mpg')).toBe('vcd'); // as ImmaScan names the films of a disc
  expect(videoKind(base, 'holiday.mpg')).toBe('MPG');
  expect(videoKind(base, 'my_track_02.mpg')).toBe('MPG');
  expect(videoKind({...base, container: 'avi'}, 'a.b.avi')).toBe('AVI');
  expect(videoKind({...base, container: 'mov'}, 'clip')).toBe('MOV');
});

test('the notes in Details, each only when it is true', () => {
  expect(videoNotes(base, false)).toEqual([]);
  expect(videoNotes({...base, subtitles: true, export_as: 'original'}, true)).toEqual(['damaged', 'subtitles', 'sidecar']);
  expect(videoNotes({...base, scan: 'failed', scan_error: 'unreadable'}, false)).toEqual(['failed']);
});

test('what the Faces tab says', () => {
  expect(faceSearch({...base, faces: false, scan: 'running'})).toBe('off'); // looked through for its pictures only
  expect(faceSearch({...base, scan: 'waiting'})).toBe('looking');
  expect(faceSearch({...base, scan: 'running'})).toBe('looking');
  expect(faceSearch({...base, scan: 'failed'})).toBe('failed');
  expect(faceSearch(base)).toBe('done');
});

test('a video that is still looked through is asked for again', () => {
  expect([base, {...base, scan: 'waiting' as const}, {...base, scan: 'running' as const}].map(looking)).toEqual([false, true, true]);
  expect(looking(null)).toBe(false);
});
