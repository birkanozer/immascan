import {useQuery} from '@tanstack/react-query';
import {api} from './api';

export type Drive = {
  id: string;
  model: string;
  state: 'empty' | 'loading' | 'ready' | 'reading' | 'encrypted' | 'unsupported' | 'error';
  disc_id: string | null;
  error: string | null;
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
  skipped_tracks: number;
  counts: Record<FileKind | 'damaged', number>;
  indexing: boolean;
  /** codes of the file index: why files may be missing from the list */
  warnings: string[];
};
export type Discs = {agents: Agent[]; discs: Disc[]; free_bytes: number; images_bytes: number};
export type DiscFile = {id: string; path: string; size: number; mtime: string | null; kind: FileKind; damaged_bytes: number};

export const RELEASES = 'https://github.com/birkanozer/immascan/releases';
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
export function listNotice(d: Disc): ('missing' | 'retry' | 'limit')[] {
  const missing = d.warnings.some((w) => w !== 'limit_reached');
  return [
    ...(missing ? (['missing'] as const) : []),
    ...(missing && d.good_bytes < d.bytes ? (['retry'] as const) : []),
    ...(d.warnings.includes('limit_reached') ? (['limit'] as const) : []),
  ];
}

/** What to call a disc's state: `done` splits into whole and damaged. */
export const discStatus = (d: Disc) => (d.state !== 'done' ? d.state : d.bad_bytes > 0 ? 'damaged' : 'whole');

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
