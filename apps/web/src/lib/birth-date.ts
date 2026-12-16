export type Precision = 'year' | 'month' | 'day';
export type BirthDate = {birth_year: number | null; birth_month: number | null; birth_day: number | null};
/** Form state: the inputs are strings, only those the precision shows are sent. */
export type BirthForm = {precision: Precision; year: string; month: string; day: string};

export const emptyBirth: BirthForm = {precision: 'year', year: '', month: '', day: ''};

export const birthForm = (p: BirthDate): BirthForm => ({
  precision: p.birth_day ? 'day' : p.birth_month ? 'month' : 'year',
  year: p.birth_year?.toString() ?? '',
  month: p.birth_month?.toString() ?? '',
  day: p.birth_day?.toString() ?? '',
});

/** API body fields; a lower precision (or no year) clears the finer parts so the API never refuses a switch. */
export function birthBody(f: BirthForm): BirthDate {
  const year = f.year ? Number(f.year) : null;
  const month = year && f.precision !== 'year' && f.month ? Number(f.month) : null;
  const day = month && f.precision === 'day' && f.day ? Number(f.day) : null;
  return {birth_year: year, birth_month: month, birth_day: day};
}

/** `1990`, `June 1990` or `15 June 1990` in the locale; empty without a year. */
export function formatBirth(p: BirthDate, locale: string): string {
  const {birth_year: y, birth_month: m, birth_day: d} = p;
  if (!y) return '';
  if (!m) return String(y);
  const at = new Date(Date.UTC(y, m - 1, d ?? 1));
  const opts: Intl.DateTimeFormatOptions = d ? {dateStyle: 'long'} : {month: 'long', year: 'numeric'};
  return new Intl.DateTimeFormat(locale, {...opts, timeZone: 'UTC'}).format(at);
}

/** Month names for a locale, January first. */
export const monthNames = (locale: string): string[] =>
  Array.from({length: 12}, (_, i) =>
    new Intl.DateTimeFormat(locale, {month: 'long', timeZone: 'UTC'}).format(new Date(Date.UTC(2000, i, 1))),
  );
