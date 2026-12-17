import type {PhotoDate} from './dates';

/** Text read from the print's border (m30, `photo.printed`): a hint the user applies or dismisses. */
export type Printed = {lines: string[]; date: PhotoDate | null; date_line: string | null};

/** What Review offers: the date hint unless the photo already has that date, and the other
 *  printed lines that could name a place (three letters or more). */
export function printedOffer(
  printed: Printed | null | undefined,
  current: PhotoDate,
): {date: PhotoDate | null; dateLine: string | null; places: string[]} | null {
  if (!printed) return null;
  const d = printed.date;
  const applied = d !== null && current.kind === d.kind && current.from === d.from && current.to === d.to;
  // once each (also the React key): the same text can be read on two borders
  const places = [...new Set(printed.lines)].filter((l) => l !== printed.date_line && (l.match(/\p{L}/gu)?.length ?? 0) >= 3);
  const date = d && !applied ? d : null;
  return date || places.length ? {date, dateLine: date ? printed.date_line : null, places} : null;
}
