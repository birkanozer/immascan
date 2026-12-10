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
