import {keepPreviousData, useQuery} from '@tanstack/react-query';
import type {Album} from './albums';
import {api} from './api';
import type {JobRow} from './jobs';
import {jobActive} from './scan';

export type Drive = {
  id: string;
  model: string;
  state: 'empty' | 'loading' | 'ready' | 'reading' | 'encrypted' | 'unsupported' | 'error';
  disc_id: string | null;
  error: string | null;
  /** its reader program can read the films of a Video CD */
  films: boolean;
};
/** A computer with the disc reader program (`builtin`: the server's own). */
export type Agent = {
  id: string;
  name: string;
  online: boolean;
  outdated: boolean;
  builtin: boolean;
  last_seen: string | null;
  drives: Drive[];
};
export type Sector = 'unread' | 'skipped' | 'bad' | 'good';
export type FileKind = 'photo' | 'video' | 'other';
export type Disc = {
  id: string;
  label: string | null;
  media: 'cd' | 'dvd';
  bytes: number;
  good_bytes: number;
  bad_bytes: number;
  state: 'new' | 'reading' | 'waiting' | 'stopped' | 'done';
  last_error: string | null;
  last_read_at: string | null;
  strip: Sector[];
  /** the numbers are null until the drive has read something */
  progress: {agent_id: string; drive: string; pass: number | null; lba: number | null; bytes_per_s: number | null} | null;
  image_bytes: number;
  /** sound tracks */
  skipped_tracks: number;
  /** of a Video CD; `missing`: there, but the read that made this image left them out */
  films: 'none' | 'missing' | 'taken';
  /** `damaged` includes the `lost` ones, of which nothing could be read */
  counts: Record<FileKind | 'damaged' | 'lost', number>;
  indexing: boolean;
  /** codes of the file index: why files may be missing from the list */
  warnings: string[];
};
export type Discs = {agents: Agent[]; discs: Disc[]; free_bytes: number; images_bytes: number};
export type DiscFile = {id: string; path: string; size: number; mtime: string | null; kind: FileKind; damaged_bytes: number; carved: boolean; import_error: string | null; /** the path of the first file of its video; null for a DVD's menus */ item: string | null};
/** The last import of a disc, or the one under way. */
export type DiscImport = {
  job_id: string;
  status: 'running' | 'done' | 'stopped' | 'failed';
  accept: boolean;
  album_id: string;
  total: number;
  added: number;
  copies: number;
  completed: number;
  /** of the added ones: accepted, but sent to Review */
  held: number;
  sideways: number;
  failed: number;
  /** the same for videos, which come after the photos; `held` counts both */
  videos_total: number;
  videos_added: number;
  videos_copies: number;
  videos_completed: number;
  videos_failed: number;
  error: string | null;
};
/** Distinct videos, a DVD title is one. `retry`: of the failed ones, those that took too long or crashed;
 * `partly`: of the new ones; `unchecked`: the import checks and takes them; `unknown`: data files that may
 * be videos; `skipped`: files past the most that the server takes from a disc. */
export type DiscVideos = Record<'new' | 'new_bytes' | 'known' | 'deleted' | 'lost' | 'failed' | 'retry' | 'partly' | 'unchecked' | 'unknown' | 'skipped', number>;
/** Distinct photos; one whose import crashed is in `new` and in `import.failed`. */
export type DiscPhotos = {
  checking: boolean;
  checked: number;
  total: number;
  new: number;
  new_bytes: number;
  known: number;
  deleted: number;
  lost: number;
  failed: number;
  new_partly: number;
  new_carved: number;
  videos: DiscVideos;
  finished: boolean;
  others: number; // files that are no photo or video, or in a format ImmaScan does not know
  import: DiscImport | null;
};
export type DiscPhotoList = {
  discs: {id: string; new: number; new_videos: number; finished: boolean; others: number; image_bytes: number}[];
  /** each photo and video once, however many discs have it */
  new: number;
  new_videos: number;
};

export const RELEASES = 'https://github.com/birkanozer/immascan/releases/latest';
export const HTTPS_HELP = 'https://github.com/birkanozer/immascan/blob/main/deploy/README.md#http-and-https';

/** Every second while something moves, else every five (the reader program polls in the same rhythm). */
export const pollMs = (d: Discs | undefined): number =>
  d?.discs.some((x) => x.state === 'reading' || x.indexing) ? 1000 : 5000;

export const useDiscs = () =>
  useQuery({queryKey: ['discs'], queryFn: () => api<Discs>('/discs'), refetchInterval: (q) => pollMs(q.state.data)});

/** The server's own reader has a record on every installation: it counts once it has been seen. */
export const shown = (a: Agent): boolean => !a.builtin || a.online || a.last_seen !== null;

/** The online drive a disc is in now. */
export function holder(agents: Agent[], discId: string): {agent: Agent; drive: Drive} | null {
  for (const agent of agents)
    if (agent.online && !agent.outdated) for (const drive of agent.drives) if (drive.disc_id === discId) return {agent, drive};
  return null;
}

/** A share of the disc in 0.1 % steps, rounded down: a disc with a damaged sector never shows 100 %. */
const share = (part: number, bytes: number): number => (bytes > 0 ? Math.floor((part * 1000) / bytes) / 1000 : 0);
export const goodShare = (d: Disc): number => share(d.good_bytes, d.bytes);
/** How far a read is: sectors that are settled, readable or given up on. */
export const readShare = (d: Disc): number => share(d.good_bytes + d.bad_bytes, d.bytes);

/** Whether parts of the disc have not been tried yet. */
export const unread = (d: Disc): boolean => d.good_bytes + d.bad_bytes < d.bytes;

/** Seconds left at the current speed; null without one. */
export const remainingTime = (d: Disc): number | null =>
  d.progress?.bytes_per_s ? (d.bytes - d.good_bytes - d.bad_bytes) / d.progress.bytes_per_s : null;

/** What the sector strip shows, for its text equivalent: the readable share and the damaged areas. */
export const stripLabel = (d: Disc): {read: number; areas: number} => ({
  read: goodShare(d),
  // a damaged cell next to an unread one shows as unread, so bytes can be bad without a bad cell
  areas: Math.max(d.strip.filter((s, i) => s === 'bad' && d.strip[i - 1] !== 'bad').length, d.bad_bytes > 0 ? 1 : 0),
});

/** What to say about an incomplete file list: retrying cannot help a disc with too many files, nor one that is read whole. */
export function listNotice(d: Disc): ('missing' | 'retry' | 'limit' | 'films')[] {
  const missing = d.warnings.some((w) => w !== 'limit_reached' && w !== 'film_errors');
  return [
    ...(missing ? (['missing'] as const) : []),
    ...(missing && d.good_bytes < d.bytes ? (['retry'] as const) : []),
    ...(d.warnings.includes('limit_reached') ? (['limit'] as const) : []),
    ...(d.warnings.includes('film_errors') ? (['films'] as const) : []),
  ];
}

/** What to call a disc's state: `done` splits into whole, damaged and a Video CD without its films. */
export const discStatus = (d: Disc) => (d.state !== 'done' ? d.state : d.films === 'missing' ? 'films' : d.bad_bytes > 0 ? 'damaged' : 'whole');

/** The one thing to offer for the disc in a drive. */
export function driveAction(drive: Drive, disc: Disc | undefined): 'read' | 'resume' | 'retry' | 'move' | 'stop' | 'none' {
  if (!disc) return 'none';
  if (disc.state === 'reading') return 'stop';
  // the API says `waiting` only while the drive that was asked for does not hold the disc: this is another one
  if (disc.state === 'waiting') return drive.state === 'ready' ? 'move' : 'stop';
  if (drive.state !== 'ready') return 'none';
  if (disc.state === 'new') return 'read';
  if (unread(disc)) return 'resume';
  return disc.bad_bytes > 0 ? 'retry' : 'none';
}

/** What it takes to get the films of a Video CD that are not read yet, beside what `driveAction` offers. */
export function filmsOffer(disc: Disc, here: ReturnType<typeof holder>): 'read' | 'update' | 'insert' | null {
  const missing = disc.films === 'missing';
  if (!(missing || (disc.films === 'taken' && unread(disc))) || (disc.state !== 'done' && disc.state !== 'stopped')) return null;
  if (here && !here.drive.films) return 'update';
  return !missing ? null : here?.drive.state === 'ready' ? 'read' : 'insert';
}

/** A byte count in the unit people read it in (powers of 1000, as disc sizes are given). */
export function sizeUnit(bytes: number): {value: number; unit: 'byte' | 'kilobyte' | 'megabyte' | 'gigabyte'} {
  if (bytes >= 1e9) return {value: bytes / 1e9, unit: 'gigabyte'};
  if (bytes >= 1e6) return {value: bytes / 1e6, unit: 'megabyte'};
  if (bytes >= 1e3) return {value: bytes / 1e3, unit: 'kilobyte'};
  return {value: bytes, unit: 'byte'};
}

/** The server's address in the pairing command. Opened as localhost it only leads the other computer to
 * itself: a placeholder instead. With https the certificate may need `--ca-cert`. */
export function pairAddress(page: Pick<Location, 'protocol' | 'hostname' | 'port'>, placeholder: string) {
  const loopback = /^(localhost|.+\.localhost|127(\.\d+){3}|\[::1\])$/.test(page.hostname);
  const host = loopback ? placeholder : page.hostname;
  return {address: `${page.protocol}//${host}${page.port && `:${page.port}`}`, loopback, https: page.protocol === 'https:'};
}

export function filesPath(id: string, kind: string, cursor: string): string {
  const q = new URLSearchParams();
  if (kind) q.set('kind', kind);
  if (cursor) q.set('cursor', cursor);
  return `/discs/${id}/files${q.size ? `?${q}` : ''}`;
}

export const photosBusy = (s: DiscPhotos | undefined): boolean => !!s && (s.checking || s.import?.status === 'running');

/** Every 2 s while something runs; `checking` is about the photos only, the check of the videos goes on behind it. */
export const photosPollMs = (s: DiscPhotos | undefined): number | false => (photosBusy(s) ? 2000 : s && s.videos.unchecked > 0 ? 5000 : false);

/** What of a disc is in ImmaScan. Asked again when the file list may have changed, and while something runs. */
export const useDiscPhotos = (disc: Disc) =>
  useQuery({
    queryKey: ['disc-photos', disc.id, disc.state, disc.indexing, disc.counts],
    queryFn: () => api<DiscPhotos>(`/discs/${disc.id}/photos`),
    refetchInterval: (q) => photosPollMs(q.state.data),
    placeholderData: keepPreviousData,
  });

/** Which parts of the disc page's "Photos and videos" show; several can at once. */
export function photosState(s: DiscPhotos, {withDeleted = false, withVideos = true, withRetry = false} = {}) {
  const run = s.import;
  const v = s.videos;
  const importing = run?.status === 'running';
  const idle = !photosBusy(s);
  const unchecked = s.checked < s.total ? s.total - s.checked : 0;
  const photos = s.new + unchecked + (withDeleted ? s.deleted : 0);
  const clips = v.new + v.unchecked + (withDeleted ? v.deleted : 0);
  const videos = withVideos || photos === 0;
  const offer = idle && s.new + s.deleted + unchecked + v.new + v.deleted + v.unchecked > 0;
  const dealt = run ? run.added + run.copies + run.completed + run.failed : 0;
  const dealtVideos = run ? run.videos_added + run.videos_copies + run.videos_completed + run.videos_failed : 0;
  // after another read an import starts by itself, only to complete damaged photos: it may well find none
  const result = idle && run && (run.status !== 'done' || dealt + dealtVideos + run.sideways > 0) ? run : null;
  const partly = s.new_partly + (videos ? v.partly : 0);
  const known = s.known + v.known;
  const missing = s.lost + s.failed + v.lost + v.failed + v.unknown + v.skipped;
  return {
    checking: s.checking,
    importing,
    done: importing ? dealt : 0,
    /** the import is past the photos: it copies the videos, or waits for the check of the ones that are left */
    copying:
      importing && !s.checking && run.videos_total > 0 && dealt >= run.total
        ? {
            step: run.videos_total - dealtVideos > v.unchecked || !v.unchecked ? ('copy' as const) : ('check' as const),
            done: dealtVideos,
            n: Math.min(dealtVideos + 1, run.videos_total),
            total: run.videos_total,
          }
        : null,
    /** photos no running job will check: the import does it first */
    unchecked,
    offer,
    ready: offer && photos + (videos ? clips + (withRetry ? v.retry : 0) : 0) > 0,
    /** how many videos the user can leave out: only next to photos */
    choice: photos > 0 ? clips : 0,
    videos,
    whole: s.new + (videos ? v.new : 0) - partly - s.new_carved,
    partly,
    result,
    // the last import's count has the crashed ones, the disc's has those of earlier imports and of the check
    failed: Math.max(s.failed, result?.failed ?? 0),
    failedVideos: v.failed,
    retry: idle ? v.retry : 0,
    nothing: idle && !offer && !s.finished && known > 0 && (!result || (run?.status === 'done' && dealt + dealtVideos === 0)),
    finished: s.finished,
    empty: !s.checking && !importing && !offer && !result && !s.finished && known + missing === 0,
  };
}

/** The new album of a disc, named as `POST /discs/photos` does (not translated: both must find the same album). */
export const discAlbum = (d: Disc): string =>
  [...(d.label ?? '').trim()].slice(0, 80).join('').trim() || `Disc ${(d.last_read_at ?? '').slice(0, 10)}`.trim();

/** The album to offer first: the one that has the name already, else '' for a new one. */
export const albumPreset = (albums: Album[] | undefined, name: string): string => albums?.find((a) => a.name === name)?.id ?? '';

const IMPORT_NOTES = ['trying', 'copy', 'crashed', 'unreadable', 'too_large', 'animated', 'not_video', 'unknown_data', 'too_many'] as const;
/** How many files are whole, partly there or lost, as `fileState` tells it of each. */
export function conditions({counts: c}: Disc) {
  return {whole: c.photo + c.video + c.other - c.damaged, partly: c.damaged - c.lost, lost: c.lost};
}

/** How much of a file is there, and what else to say about it: how it was found, why it was not imported. */
export function fileState(f: DiscFile) {
  const condition = f.damaged_bytes === 0 ? 'whole' : f.damaged_bytes < f.size ? 'partly' : 'lost';
  const notes: ('carved' | 'lost' | (typeof IMPORT_NOTES)[number])[] = [];
  if (f.carved) notes.push('carved');
  if (condition === 'lost' && (f.kind === 'photo' || f.item !== null)) notes.push('lost');
  if (f.import_error) notes.push(IMPORT_NOTES.find((n) => n === f.import_error) ?? 'unreadable');
  return {condition, notes} as const;
}

const TITLE = /(?:^|\/)video_ts\/vts_(\d{2})_([1-9])\.vob$/i;
const MENU = /(?:^|\/)video_ts\/(?:video_ts|vts_\d{2}_0)\.vob$/i;
/** A line of the files table. `title`: the number of a DVD title, whose `parts` files are one video; `file` is then its first one with the sums of all. */
export type FileRow = {file: DiscFile; title: number | null; parts: number; menu: boolean};

/** The files as the user sees them: the files of a DVD title are one line, put together as the server does it. */
export function fileRows(files: DiscFile[], more: boolean): FileRow[] {
  const titles = new Map<string, Map<number, DiscFile>>();
  const groups: {files: Map<number, DiscFile>; title: number | null}[] = [];
  for (const f of files) {
    const at = f.item === null ? null : TITLE.exec(f.path);
    const part = Number(at?.[2]);
    const open = at && titles.get(f.item!);
    if (open && !open.has(part)) {
      open.set(part, f);
      continue;
    }
    const group = {files: new Map([[part, f]]), title: at && Number(at[1])};
    if (at && !open) titles.set(f.item!, group.files);
    groups.push(group);
  }
  const last = files.at(-1);
  return groups
    .filter((g) => !(more && g.title !== null && [...g.files.values()].some((f) => f === last))) // the rest of it is in the next page
    .map(({files: byPart, title}) => {
      const parts = [...byPart].sort(([a], [b]) => a - b);
      const all = parts.map(([, f]) => f);
      const first = all[0]!;
      const menu = first.item === null && MENU.test(first.path);
      if (title === null) return {file: first, title, parts: 1, menu};
      const size = all.reduce((n, f) => n + f.size, 0);
      const damaged = all.reduce((n, f) => n + f.damaged_bytes, 0);
      // a file of the title that is not there is damage too, but does not make the rest lost
      const gaps = parts.at(-1)![0] - parts.length;
      return {file: {...first, size, damaged_bytes: gaps > 0 ? Math.max(damaged, Math.min(damaged + gaps, size - 1)) : damaged}, title, parts: parts.length, menu};
    });
}

/** The discs that a job works on or waits for: any (file list, check, import) or one of `kind`. */
export const discsWithJob = (jobs: JobRow[], kind?: string): Set<unknown> =>
  new Set(jobs.filter((j) => (kind ? j.kind === kind : j.kind.startsWith('disc_')) && jobActive(j.status)).map((j) => j.payload?.disc_id));

/** What to offer above the list of discs. */
export function listState(list: DiscPhotoList, importing: Set<unknown>) {
  const pending = list.discs.filter((d) => d.new + d.new_videos > 0);
  const finished = list.discs.filter((d) => d.finished);
  return {
    pending: pending.length,
    startable: pending.some((d) => !importing.has(d.id)),
    finished: finished.map((d) => d.id),
    others: finished.reduce((n, d) => n + d.others, 0),
    bytes: finished.reduce((n, d) => n + d.image_bytes, 0),
  };
}

/** What to say about the discs an "Accept all" left out. */
export function skippedDiscs(skipped: {id: string; code: string}[] = [], stillBusy: Set<unknown>) {
  const busy = skipped.filter((x) => (x.code === 'disc_busy' || x.code === 'disc_importing') && stillBusy.has(x.id));
  const failed = skipped.filter((x) => !['nothing_to_import', 'disc_busy', 'disc_importing'].includes(x.code));
  return {
    busy: busy.map((x) => x.id),
    failed: [...new Set(failed.map((x) => x.code))].map((code) => ({code, ids: failed.filter((x) => x.code === code).map((x) => x.id)})),
  };
}
