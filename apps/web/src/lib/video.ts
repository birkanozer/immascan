/** What the API says about a video (`photo.video`, null for a photo). */
export type Video = {
  duration_ms: number | null; // null until it is looked through
  width: number;
  height: number;
  container: string; // ffmpeg's name of the format
  codec: string;
  playable: boolean; // by a browser
  strip: boolean;
  export_as: 'mp4' | 'mov' | 'original';
  subtitles: boolean; // it has some, which are not exported
  scan: 'waiting' | 'running' | 'done' | 'failed';
  progress: number;
  scan_error: string | null;
  faces: boolean; // they are (or were) looked for
};

const [SECOND, MINUTE, HOUR] = [1000, 60_000, 3_600_000];

/** "12:34" or "1:02:03", as players show it; `hours`: "0:03:12". */
export function clock(ms: number, hours = ms >= HOUR): string {
  const s = Math.floor(ms / SECOND);
  const parts = hours ? [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60] : [Math.floor(s / 60), s % 60];
  return parts.map((n, i) => (i ? String(n).padStart(2, '0') : n)).join(':');
}

/** "1 hr 2 min", "13 min", "6 sec"; `long`: "13 minutes", also for screen readers. */
export function spoken(ms: number, locale: string, unitDisplay: 'short' | 'long' = 'short'): string {
  const unit = (n: number, name: string) => new Intl.NumberFormat(locale, {style: 'unit', unit: name, unitDisplay}).format(n);
  const s = Math.max(1, Math.round(ms / SECOND));
  if (s < 60) return unit(s, 'second');
  const min = Math.round(ms / MINUTE);
  const [h, m] = [Math.floor(min / 60), min % 60];
  return [h > 0 && unit(h, 'hour'), m > 0 && unit(m, 'minute')].filter(Boolean).join(' ');
}

/** What a video is called, with its length for those who cannot see its badge. */
export const withLength = (label: string, v: Video, locale: string): string =>
  v.duration_ms === null ? label : `${label}, ${spoken(v.duration_ms, locale, 'long')}`;

/** `dvd` or `vcd`, else the ending of its name ("AVI"): `mpeg` is the format of both discs and of .mpg files.
 * ImmaScan itself names the films of a Video CD `track_02.mpg`. */
export function videoKind(v: Video, name: string): string {
  const ext = /\.(\w+)$/.exec(name)?.[1].toUpperCase();
  if (v.container === 'mpeg' && ext === 'VOB') return 'dvd';
  if (v.container === 'mpeg' && (ext === 'DAT' || /^track_\d+\.mpg$/.test(name))) return 'vcd';
  return ext ?? v.container.toUpperCase();
}

/** Keys of `review.video.notes`. */
export const videoNotes = (v: Video, damaged: boolean) =>
  (
    [
      ['damaged', damaged],
      ['failed', v.scan === 'failed'],
      ['subtitles', v.subtitles],
      ['sidecar', v.export_as === 'original'],
    ] as const
  ).flatMap(([key, shown]) => (shown ? [key] : []));

/** ImmaScan is still to look through it: its length, strip and faces are to come. */
export const looking = (v: Video | null | undefined): boolean => v?.scan === 'waiting' || v?.scan === 'running';

/** What the Faces tab says; `off`: no faces are looked for in it. */
export const faceSearch = (v: Video): 'off' | 'looking' | 'failed' | 'done' =>
  !v.faces ? 'off' : looking(v) ? 'looking' : v.scan === 'failed' ? 'failed' : 'done';
