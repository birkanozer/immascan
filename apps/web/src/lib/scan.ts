import type {ExportFormat} from './albums';
import type {PathLabel} from './scanner-paths';
export type Presets = {dpi: number | null; mode: string | null; auto_colour: boolean | null};
/** One way into a scanner, in preference order. The API also sends the device name or address; the UI never shows them (they can carry a serial). */
export type ScannerPath = {id: string; kind: 'sane' | 'escl_manual'; label: PathLabel; preferred: boolean};
export type Scanner = {id: string; kind: 'sane' | 'escl_manual'; name: string; model: string; presets: Presets; paths: ScannerPath[]};
export type Detected = {device: string; model: string};
/** An eSCL scanner that answered mDNS, not added yet. */
export type Discovered = {url: string; model: string};
export type Options = {resolutions: number[]; modes: string[]; formats: string[]; missing_path?: string | null};
export type JobStatus = 'queued' | 'running' | 'done' | 'failed';
export type Job = {id: string; status: JobStatus; progress: number; error: string | null; payload?: Record<string, unknown>};
export type ScanRow = {
  id: string;
  source: 'scan' | 'import';
  original_name: string | null;
  width: number;
  height: number;
  created_at: string;
  export_format: ExportFormat | null; // chosen for this scan; null: as the album
  file_format: ExportFormat; // of the stored file
  path_label: PathLabel | null; // the way it went; null: imports and old scans
  fallback_from: PathLabel | null; // the first way that was not reachable
};
export type ImportResult = {items: {name: string | null; job: Job | null; error: string | null}[]};
export type Platform = {
  arch: string;
  version: string;
  sane_backends: string[];
  usb_bus: boolean;
  mdns: boolean;
  scanners: {sane: number; escl: number};
  epsonscan2: DriverStatus;
  worker: WorkerState;
  low_memory: {on: boolean; by: 'env' | 'memory'; memory_mb: number | null};
  matrix: {platforms: string[]; features: {id: string; support: Record<string, string>}[]; notes: string[]};
};

export type DriverStatus = {
  state: 'absent' | 'prepared' | 'failed';
  version: string | null;
  arch: string | null;
  plugin: boolean;
  prepared_at: string | null;
  log_tail: string[];
  pending: boolean; // the watcher has not caught up with a change yet
  stalled: boolean; // ...for long: the drivers service is not running
  kept: string | null; // after a failure: the version still in use
  unused: string[];
};

type DriverEntry = Drivers['allowlist'][number];
export type Drivers = {
  allowlist: {
    brand: string;
    product: string;
    name: string;
    version: string;
    arch: string;
    kind: 'bundle' | 'core' | 'plugin' | 'source';
    sha256: string;
    size: number;
  }[];
  files: {sha256: string; name: string; version: string; arch: string; kind: string}[];
  licence_accepted: boolean;
  status: DriverStatus;
  network: string[];
  arch: string;
  releases: {version: string; devices: number; models: string[]}[];
  scanners: DriverScanner[];
  brands: {id: string; name: string; driver: string; site: string; status: 'supported' | 'planned'}[];
};

/** An Epson scanner seen now; `releases`: [] none ImmaScan knows, null cannot tell. */
export type DriverScanner = {name: string; usb: string | null; releases: string[] | null};

export type DriverUpload = {
  items: {
    name: string | null;
    result: 'accepted' | 'duplicate' | 'rejected' | null;
    reason: string | null;
    file: {arch: string; version: string} | null;
    error: string | null;
  }[];
};

/** Release order, numeric per part: 6.7.10.0 is newer than 6.7.9.0. */
function newerRelease(a: string, b: string): number {
  const pa = a.split('.').map(Number);
  const pb = b.split('.').map(Number);
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) if ((pa[i] ?? 0) !== (pb[i] ?? 0)) return (pa[i] ?? 0) - (pb[i] ?? 0);
  return 0;
}

/** The file to download per arch: the newest bundle or source ImmaScan knows (inner debs are
 * accepted too, but Epson publishes the bundle). */
export function newestDownloads(allowlist: DriverEntry[]): DriverEntry[] {
  const best = new Map<string, DriverEntry>();
  for (const e of allowlist) {
    const cur = best.get(e.arch);
    if ((e.kind === 'bundle' || e.kind === 'source') && (!cur || newerRelease(e.version, cur.version) > 0)) best.set(e.arch, e);
  }
  return [...best.values()].sort((a, b) => a.arch.localeCompare(b.arch));
}

export const jobActive = (s: JobStatus) => s === 'queued' || s === 'running';

/** The worker container (`up`/`down`); null when the app container runs every job itself. */
export type WorkerState = 'up' | 'down' | null;

/** Jobs wait for a worker container that is not running (scans run in the app container). */
export const workerMissing = (worker: WorkerState, jobs: {kind: string; status: JobStatus}[]) =>
  worker === 'down' && jobs.some((j) => j.status === 'queued' && j.kind !== 'scan');

/** 600 dpi when offered (the default of the spec), else the closest below it, else the lowest. */
export function pickDpi(resolutions: number[]): number | undefined {
  const below = resolutions.filter((d) => d <= 600);
  return below.length ? Math.max(...below) : resolutions.length ? Math.min(...resolutions) : undefined;
}

/** The dpi a scan starts with: the first preset the device offers (album, then scanner), else
 * `pickDpi`. */
export const startDpi = (resolutions: number[], ...presets: (number | null)[]) =>
  presets.find((p) => p !== null && resolutions.includes(p)) ?? pickDpi(resolutions);

/** The colour mode a scan starts with: the first preset offered, else colour, else the first. */
export const startMode = (modes: string[], ...presets: (string | null)[]) =>
  presets.find((p) => p !== null && modes.includes(p)) ?? (modes.includes('color') ? 'color' : modes[0]);

/** The Scan page remembers the scanner used last (this browser only). */
export const LAST_SCANNER = 'immascan.scanner';

/** The scanner the Scan page starts with: the one picked, else the album's, else the last one
 * used, else the first. A removed scanner is skipped. */
export function startScanner(ids: string[], picked: string, last: string | null, album: string | null = null): string {
  return [picked, album, last].find((id) => id !== null && ids.includes(id)) ?? ids[0] ?? '';
}

/** True when the only image format the scanner delivers is JPEG (lossy); PDF does not count. */
export function lossyOnly(formats: string[]): boolean {
  const images = formats.filter((f) => f.startsWith('image/'));
  return images.length > 0 && images.every((f) => f === 'image/jpeg');
}

/** True when the scanner cannot reach 600 dpi, the spec's default for prints. */
export const lowDpi = (resolutions: number[]) => resolutions.length > 0 && Math.max(...resolutions) < 600;

/** Client-side pre-filter by extension; the server still checks the content. */
export const importable = (name: string) => /\.(jpe?g|png|tiff?)$/i.test(name);

/** The Scan page's choice about automatic colour correction: follow the setting, or force on/off. */
export type ColourChoice = '' | 'true' | 'false';
export const colourValue = (c: ColourChoice): boolean | null => (c === '' ? null : c === 'true');
export const colourChoice = (v: boolean | null): ColourChoice => (v === null ? '' : v ? 'true' : 'false');

/** The file to get for a scanner: the newest one for `arch` among the releases that support it. */
export const fileFor = (allowlist: DriverEntry[], arch: string, releases: string[]) =>
  newestDownloads(allowlist.filter((e) => releases.includes(e.version))).find((e) => e.arch === arch);

/** The one file that serves every given scanner, or undefined when they need different ones. */
export function commonFile(allowlist: DriverEntry[], arch: string, scanners: DriverScanner[]) {
  const files = scanners.map((s) => fileFor(allowlist, arch, s.releases ?? []));
  return files.every((f) => f && f.sha256 === files[0]?.sha256) ? files[0] : undefined;
}

/** Whether a driver file (not a lone plugin) of a release supporting the scanner is added. */
export const hasSupporting = (files: Drivers['files'], arch: string, releases: string[]) =>
  files.some((f) => f.arch === arch && f.kind !== 'plugin' && releases.includes(f.version));

/** The connected scanners a release does not support while another known one does (R1:
 * accepted, with this warning); a device no known release supports is no reason to warn. */
export const unsupportedBy = (version: string, scanners: DriverScanner[]) =>
  scanners.filter((s) => s.releases?.length && !s.releases.includes(version)).map((s) => s.name);
