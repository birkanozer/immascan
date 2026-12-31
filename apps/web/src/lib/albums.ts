import {useQuery} from '@tanstack/react-query';
import {api} from './api';
import type {DefaultPreset, KeepTone} from './colour';
import type {PhotoDate} from './dates';
import type {PhotoPlace} from './meta';

/** File format of an exported photo. */
export const EXPORT_FORMATS = ['jpeg', 'tiff', 'png'] as const;
export type ExportFormat = (typeof EXPORT_FORMATS)[number];

/** The format a scan will be exported in: its own choice, else its album's, else JPEG. */
export const effectiveFormat = (scan: ExportFormat | null, album: ExportFormat | null): ExportFormat => scan ?? album ?? 'jpeg';

export type AlbumPresets = {
  scanner_id: string | null;
  dpi: number | null;
  mode: string | null;
  auto_colour: boolean | null;
  colour_preset: DefaultPreset | null;
  keep_tone: KeepTone | null;
  auto_split: boolean | null;
  disc_colour: boolean | null; // correct the colours of photos from a disc; null: off
  export_format: ExportFormat | null; // null: JPEG
};
/** `builtin` is the Default album: no presets, no bulk values, named by the UI (`name` is null). */
export type Album = {id: string; name: string | null; builtin: boolean; presets: AlbumPresets; date: PhotoDate; place: PhotoPlace | null; photos: number};

export const DEFAULT_ALBUM = 'default';
export const NO_PRESETS: AlbumPresets = {scanner_id: null, dpi: null, mode: null, auto_colour: null, colour_preset: null, keep_tone: null, auto_split: null, disc_colour: null, export_format: null};

/** The Default album before (or without) the album list: the Scan page never waits for it. */
export const DEFAULT: Album = {id: DEFAULT_ALBUM, name: null, builtin: true, presets: NO_PRESETS, date: {kind: 'none', from: null, to: null, text: null}, place: null, photos: 0};

export const useAlbums = () => useQuery({queryKey: ['albums'], queryFn: () => api<Album[]>('/albums')});

/** Open Split after a scan: the album's choice, else the setting (default on). */
export const autoSplit = (album: boolean | null | undefined, setting: boolean | undefined) => album ?? setting !== false;
