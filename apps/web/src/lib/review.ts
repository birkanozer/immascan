import {photoPending} from './selection';

/** The photos of one view of Review; with `disc` those of a disc, with `unsure` those that may be sideways. */
export const photosPath = (view: 'review' | 'ready', disc: string | null, unsure: boolean): string =>
  `/photos?status=${view}${disc ? `&disc=${encodeURIComponent(disc)}` : ''}${unsure ? '&unsure=true' : ''}`;

type Listed = Parameters<typeof photoPending>[0] & {id: string};

/** The list of the photos that may be sideways, loaded again: one the user turned is not unsure any more, but it
 * stays where it was (it may need another turn). `load` asks for one that is still being worked on (null: gone). */
export async function mergeTurned<P extends Listed>(unsure: P[], before: P[] | undefined, load: (id: string) => Promise<P | null>): Promise<P[]> {
  const listed = new Set(unsure.map((p) => p.id));
  const turned = await Promise.all((before ?? []).filter((p) => !listed.has(p.id)).map((p) => (photoPending(p) ? load(p.id) : p)));
  return [...unsure, ...turned.filter((p) => p !== null)].sort((a, b) => (a.id < b.id ? -1 : 1)); // the API's order
}
