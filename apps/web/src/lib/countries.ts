import bboxes from '@/gazetteer/country-bboxes.json';
import type {Bbox} from './map-style';

const boxes = bboxes as Record<string, number[]>;

/** The region name after picking a country: the country's own name, unless the user typed a name
 * of their own since the last pick (then theirs stays). */
export const nameAfterPick = (current: string, typedByUser: boolean, picked: string): string => (typedByUser ? current : picked);

/** Countries (ISO alpha-2 code, name in the UI language) sorted by name, with their bounding box. */
export function countryList(locale: string): {code: string; name: string; bbox: Bbox}[] {
  const names = new Intl.DisplayNames(locale, {type: 'region'});
  return Object.entries(boxes)
    .flatMap(([code, bbox]) => {
      const name = names.of(code);
      return name && name !== code ? [{code, name, bbox: bbox as Bbox}] : [];
    })
    .sort((a, b) => a.name.localeCompare(b.name, locale));
}

/** A box as the corner fields hold it: four decimals at most, as strings. */
export const roundBox = (b: number[]): string[] => b.map((v) => String(Number(v.toFixed(4))));

/** The country whose box the corner fields hold ('' when none), so the dropdown shows the pick. */
export const countryOf = (list: {code: string; bbox: Bbox}[], corners: string[]): string =>
  list.find((c) => roundBox(c.bbox).join() === corners.join())?.code ?? '';

/** Ids ordered by the name shown for them, with the UI locale's collation (Turkish ı before İ). */
export const byLabel = (ids: string[], label: (id: string) => string, locale: string): string[] => {
  const {compare} = new Intl.Collator(locale);
  return ids.map((id) => ({id, name: label(id)})).sort((a, b) => compare(a.name, b.name)).map((x) => x.id);
};
