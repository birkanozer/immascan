import {type Job, jobActive} from './scan';

export type DownloadJob = Job & {
  kind: string;
  payload: Record<string, unknown>;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
};

const clamp01 = (v: number): number => (Number.isFinite(v) ? Math.min(1, Math.max(0, v)) : 0);

/** Integer percentage (0..100) for display and aria-valuenow. */
export function progressPercent(progress: number): number {
  return Math.round(clamp01(progress) * 100);
}

/** Format byte count in MB matching the existing regions list (one decimal below 10 MB). */
export function formatMb(bytes: number): string {
  const safe = Number.isFinite(bytes) && bytes > 0 ? bytes : 0;
  return `${(safe / 1e6).toFixed(safe < 1e7 ? 1 : 0)} MB`;
}

/** Percent text, plus downloaded / total MB when totalBytes is known. */
export function formatProgress(progress: number, totalBytes?: number | null): string {
  const frac = clamp01(progress);
  const pct = `${Math.round(frac * 100)}%`;
  if (totalBytes == null || !Number.isFinite(totalBytes) || totalBytes <= 0) return pct;
  return `${pct} (${formatMb(frac * totalBytes).replace(/ MB$/, '')} / ${formatMb(totalBytes)})`;
}

/** True while any download job is queued or running (controls polling). */
export function hasActiveDownloads(jobs: readonly Pick<DownloadJob, 'status'>[]): boolean {
  return jobs.some((j) => jobActive(j.status));
}

/**
 * Rows to show in a download list:
 * - queued or running jobs (always)
 * - failed / cancelled jobs that ended since the page opened (or were seen active/started here)
 * - done jobs disappear (their target list refetches instead)
 * Sorted oldest-first by id (UUIDv7) so queued items stay in stable queue order.
 * shortcut: callers fetch limit=50 newest-first, so >50 newer jobs of the same kind can hide an older queued one; upgrade by filtering status server-side.
 */
export function visibleDownloads(
  jobs: readonly DownloadJob[],
  openedAtMs: number,
  seenIds: ReadonlySet<string> = new Set(),
): DownloadJob[] {
  return jobs
    .filter((j) => {
      if (jobActive(j.status)) return true;
      if (j.status === 'done') return false;
      if (seenIds.has(j.id)) return true;
      const finished = j.finished_at ? Date.parse(j.finished_at) : Number.NaN;
      return Number.isFinite(finished) && finished >= openedAtMs;
    })
    .sort((a, b) => a.id.localeCompare(b.id));
}

export function regionName(job: Pick<DownloadJob, 'payload'>): string {
  return typeof job.payload.name === 'string' ? job.payload.name : '';
}

export function regionZoom(job: Pick<DownloadJob, 'payload'>): number | null {
  return typeof job.payload.maxzoom === 'number' && Number.isFinite(job.payload.maxzoom) ? job.payload.maxzoom : null;
}

export function packId(job: Pick<DownloadJob, 'payload'>): string {
  return typeof job.payload.pack === 'string' ? job.payload.pack : '';
}

export function jobTotalBytes(
  job: Pick<DownloadJob, 'id'>,
  estimates?: Readonly<Record<string, number>>,
): number | null {
  const est = estimates?.[job.id];
  return typeof est === 'number' && Number.isFinite(est) && est > 0 ? est : null;
}
