/** "Show what changed" pairs the look shown now with the one shown before the latest change. A
 * look counts once it has rested LOOK_REST_MS (a dragged slider compares with where it started);
 * keys are `photoId:settings`, so another photo's looks never pair with this one's. */
export const LOOK_REST_MS = 400;

export type Rested<T> = {key: string; look: T}[];

/** The rested looks after `look` (key `key`) rested: the last two, newest last. */
export const rest = <T>(r: Rested<T>, key: string, look: T): Rested<T> => (r.at(-1)?.key === key ? r : [...r.slice(-1), {key, look}]);

/** The look to compare the shown one (`shownKey`) with: the newest rested look of this photo that
 * differs from it; null when there is none (compare with the original). */
export const previousLook = <T>(r: Rested<T>, photoId: string, shownKey: string): T | null =>
  r.filter((x) => x.key !== shownKey && x.key.startsWith(`${photoId}:`)).at(-1)?.look ?? null;
