// Downloading photos in the browser from the Export page (`/downloads`). Not the map and place packs of `downloads.ts`.

/** The Target choice that is no saved target. */
export const THIS_COMPUTER = 'this-computer';

/** Where the tab keeps the download that the Export page shows. */
export const DOWNLOAD_KEY = 'photo-download-job';

export const MAX_DOWNLOAD = 50;

/** `GET /downloads/{job_id}` */
export type PhotoDownloadStatus = {
  status: 'queued' | 'running' | 'done' | 'failed';
  error: string | null;
  progress: number; // 0..1
  ready: boolean; // done, and the files are still there
  count: number;
  size: number;
  name: string | null;
  failed: {photo_id: string; error: string}[];
};

/** The Target shown: the chosen one while it exists, else the first saved one, else this computer.
 * '' while the targets load, so nothing flashes by. `ids` is null when they could not be loaded. */
export function targetValue(chosen: string, ids: string[] | null, loading: boolean): string {
  if (loading) return '';
  if (chosen === THIS_COMPUTER || ids?.includes(chosen)) return chosen;
  return ids?.[0] ?? THIS_COMPUTER;
}

type Pickable = {id: string; media: 'photo' | 'video'};

/** Why the ticked ones cannot be downloaded; null when they can. */
export function downloadBlock(chosen: Pickable[]): 'none' | 'tooMany' | 'video' | null {
  if (!chosen.length) return 'none';
  if (chosen.some((c) => c.media === 'video')) return 'video';
  return chosen.length > MAX_DOWNLOAD ? 'tooMany' : null;
}

/** The first photos in list order that were not downloaded yet, as many as one download takes. */
export const nextPhotos = (list: Pickable[], downloaded: ReadonlySet<string>): string[] =>
  list
    .filter((c) => c.media === 'photo' && !downloaded.has(c.id))
    .slice(0, MAX_DOWNLOAD)
    .map((c) => c.id);

/** Whether to offer the next ones: the ticked set cannot go as it is, or a download was made already. */
export const offerNext = (block: ReturnType<typeof downloadBlock>, downloaded: ReadonlySet<string>) =>
  block === 'tooMany' || block === 'video' || downloaded.size > 0;

/** What the tab keeps of a download: the job and the photos asked for. */
export type KeptDownload = {job: string; ids: string[]};

/** null for nothing kept, or anything that is not that. */
export function readKept(raw: string | null): KeptDownload | null {
  try {
    const v = JSON.parse(raw ?? 'null') as Partial<KeptDownload> | null;
    return typeof v?.job === 'string' && Array.isArray(v.ids) ? {job: v.job, ids: v.ids} : null;
  } catch {
    return null;
  }
}
