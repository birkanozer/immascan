import {describe, expect, test} from 'bun:test';
import {
  type DownloadJob,
  formatMb,
  formatProgress,
  hasActiveDownloads,
  jobTotalBytes,
  packId,
  progressPercent,
  regionName,
  regionZoom,
  visibleDownloads,
} from './downloads';

const OPENED = Date.parse('2026-12-15T10:00:00Z');

const job = (over: Partial<DownloadJob> & {id: string}): DownloadJob => ({
  kind: 'tile_region',
  status: 'queued',
  progress: 0,
  error: null,
  payload: {name: 'Germany', maxzoom: 12},
  created_at: '2026-12-15T09:59:00Z',
  started_at: null,
  finished_at: null,
  ...over,
});

describe('progressPercent', () => {
  test('rounds 0..1 into 0..100 and clamps out-of-range values', () => {
    expect(progressPercent(0)).toBe(0);
    expect(progressPercent(0.426)).toBe(43);
    expect(progressPercent(1)).toBe(100);
    expect(progressPercent(-0.2)).toBe(0);
    expect(progressPercent(1.5)).toBe(100);
    expect(progressPercent(Number.NaN)).toBe(0);
  });
});

describe('formatMb', () => {
  test('shows one decimal below 10 MB and whole MB from 10 MB up', () => {
    expect(formatMb(0)).toBe('0.0 MB');
    expect(formatMb(2_500_000)).toBe('2.5 MB');
    expect(formatMb(9_940_000)).toBe('9.9 MB');
    expect(formatMb(10_000_000)).toBe('10 MB');
    expect(formatMb(125_400_000)).toBe('125 MB');
    expect(formatMb(-5)).toBe('0.0 MB');
  });
});

describe('formatProgress', () => {
  test('returns percent only when totalBytes is unknown or invalid', () => {
    expect(formatProgress(0)).toBe('0%');
    expect(formatProgress(0.37)).toBe('37%');
    expect(formatProgress(0.5, null)).toBe('50%');
    expect(formatProgress(0.5, 0)).toBe('50%');
    expect(formatProgress(0.5, Number.NaN)).toBe('50%');
  });

  test('includes downloaded and total MB when totalBytes is known', () => {
    expect(formatProgress(0.5, 12_000_000)).toBe('50% (6.0 / 12 MB)');
    expect(formatProgress(0.5, 24_000_000)).toBe('50% (12 / 24 MB)');
    expect(formatProgress(0, 4_200_000)).toBe('0% (0.0 / 4.2 MB)');
    expect(formatProgress(1, 4_200_000)).toBe('100% (4.2 / 4.2 MB)');
  });
});

describe('hasActiveDownloads', () => {
  test('true only while any job is queued or running', () => {
    expect(hasActiveDownloads([])).toBe(false);
    expect(hasActiveDownloads([job({id: '1', status: 'done'}), job({id: '2', status: 'failed'})])).toBe(false);
    expect(hasActiveDownloads([job({id: '1', status: 'done'}), job({id: '2', status: 'queued'})])).toBe(true);
    expect(hasActiveDownloads([job({id: '1', status: 'running'})])).toBe(true);
  });
});

describe('visibleDownloads', () => {
  test('shows queued and running, hides done and old failures, keeps failures since page opened', () => {
    const items = [
      job({id: 'j5', status: 'queued'}),
      job({id: 'j4', status: 'running', progress: 0.4}),
      job({id: 'j3', status: 'done', finished_at: '2026-12-15T10:00:10Z'}),
      job({id: 'j2', status: 'failed', error: 'cancelled', finished_at: '2026-12-15T10:00:05Z'}),
      job({id: 'j1', status: 'failed', error: 'tile_source_unreachable', finished_at: '2026-12-15T09:55:00Z'}),
    ];
    expect(visibleDownloads(items, OPENED).map((j) => j.id)).toEqual(['j2', 'j4', 'j5']);
  });

  test('keeps failed/cancelled job tracked during session even if server clock precedes openedAtMs', () => {
    const cancelled = job({
      id: 'j1',
      status: 'failed',
      error: 'cancelled',
      finished_at: '2026-12-15T09:59:58Z',
    });
    expect(visibleDownloads([cancelled], OPENED)).toEqual([]);
    expect(visibleDownloads([cancelled], OPENED, new Set(['j1'])).map((j) => j.id)).toEqual(['j1']);
  });

  test('two queued regions, first cancelled: first shows cancelled, second continues and then disappears when done', () => {
    const seen = new Set(['r1', 'r2']);
    const afterCancel = [
      job({id: 'r2', status: 'running', progress: 0.25, payload: {name: 'Region 2', maxzoom: 11}}),
      job({
        id: 'r1',
        status: 'failed',
        error: 'cancelled',
        finished_at: '2026-12-15T10:00:02Z',
        payload: {name: 'Region 1', maxzoom: 12},
      }),
    ];
    const shown1 = visibleDownloads(afterCancel, OPENED, seen);
    expect(shown1.map((j) => [j.id, j.status, j.error])).toEqual([
      ['r1', 'failed', 'cancelled'],
      ['r2', 'running', null],
    ]);
    expect(hasActiveDownloads(afterCancel)).toBe(true);

    const afterSecondDone = [
      job({id: 'r2', status: 'done', progress: 1, finished_at: '2026-12-15T10:00:20Z'}),
      afterCancel[1],
    ];
    const shown2 = visibleDownloads(afterSecondDone, OPENED, seen);
    expect(shown2.map((j) => [j.id, j.status, j.error])).toEqual([['r1', 'failed', 'cancelled']]);
    expect(hasActiveDownloads(afterSecondDone)).toBe(false);
  });
});

describe('payload extractors', () => {
  test('extracts region name, zoom, pack id and total bytes', () => {
    const r = job({id: 'r1', payload: {name: 'Istanbul', maxzoom: 13}});
    expect(regionName(r)).toBe('Istanbul');
    expect(regionZoom(r)).toBe(13);
    expect(jobTotalBytes(r, {r1: 15_000_000})).toBe(15_000_000);
    expect(jobTotalBytes(r, {})).toBeNull();

    const p = job({id: 'p1', kind: 'geo_pack', payload: {pack: 'TR'}});
    expect(packId(p)).toBe('TR');
    expect(regionZoom(p)).toBeNull();
    expect(jobTotalBytes(p)).toBeNull();
    expect(jobTotalBytes(p, {p1: 0})).toBeNull();
  });
});
