export type Presets = {dpi: number | null; mode: string | null; auto_colour: boolean | null};
export type Scanner = {id: string; kind: 'sane' | 'escl_manual'; name: string; model: string; device: string; presets: Presets};
export type Detected = {device: string; model: string};
export type Options = {resolutions: number[]; modes: string[]; formats: string[]};
export type JobStatus = 'queued' | 'running' | 'done' | 'failed';
export type Job = {id: string; status: JobStatus; progress: number; error: string | null; payload?: Record<string, unknown>};
export type ScanRow = {
  id: string;
  source: 'scan' | 'import';
  original_name: string | null;
  width: number;
  height: number;
  created_at: string;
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
  matrix: {platforms: string[]; features: {id: string; support: Record<string, string>}[]; notes: string[]};
};

export type DriverStatus = {
  state: 'absent' | 'prepared' | 'failed';
  version: string | null;
  arch: string | null;
  plugin: boolean;
  prepared_at: string | null;
  log_tail: string[];
  restart_needed: boolean;
};

export type Drivers = {
  allowlist: {name: string; version: string; arch: string; kind: string; sha256: string; page: string}[];
  files: {sha256: string; name: string; version: string; arch: string; kind: string}[];
  licence_accepted: boolean;
  status: DriverStatus;
  network: string[];
};

export type DriverUpload = {
  items: {name: string | null; result: 'accepted' | 'duplicate' | 'unknown' | null; error: string | null}[];
};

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
