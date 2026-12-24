import type {PhotoMeta} from './meta';

/** The file on a disc that a photo came as (`photo.original`; null for a photo cut from a scan). */
export type Original = {
  name: string;
  disc_id: string | null;
  format: string;
  taken_at: string | null; // the camera's date and time, in no time zone
  file_date: string | null;
  camera: string | null;
  lat: number | null;
  lon: number | null;
  doubtful: boolean; // the camera's clock was probably wrong
  hint: boolean; // its date and place are offered: neither applied nor dismissed yet
  damaged: boolean;
  carved: boolean;
};

/** What Apply would take from the photo's file: the camera's date, else the file's own, and the place. */
export function originalOffer({original: o, place_settled}: PhotoMeta) {
  if (!o?.hint) return null;
  const source = o.taken_at ? 'camera' : o.file_date ? 'file' : null;
  const place = o.lat !== null && o.lon !== null && !place_settled ? {lat: o.lat, lon: o.lon} : null;
  return source || place ? ({source, at: o.taken_at ?? o.file_date, camera: o.camera, place, doubtful: o.doubtful} as const) : null;
}

/** A day, or a day and a time as the camera's clock showed it. */
export const shownTime = (at: string, locale: 'en' | 'tr'): string =>
  new Intl.DateTimeFormat(locale === 'tr' ? 'tr-TR' : 'en-GB', {timeZone: 'UTC', dateStyle: 'medium', ...(at.length > 10 && {timeStyle: 'short'})}).format(
    new Date(at.length > 10 ? `${at}Z` : at),
  );
