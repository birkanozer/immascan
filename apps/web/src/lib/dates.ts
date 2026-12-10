// Fuzzy photo dates: typed text (EN + TR) <-> {kind, from, to}. The API re-validates the range
// (apps/api dates.py), so keep the kinds and their canonical ranges in step with it.
export type DateKind = 'exact' | 'month' | 'year' | 'season' | 'decade' | 'range' | 'none';
export type PhotoDate = {kind: DateKind; from: string | null; to: string | null; text: string | null};

const fold = (s: string) =>
  s.toLowerCase().normalize('NFD').replace(/\p{M}/gu, '').replace(/ı/g, 'i').replace(/[’‘`]/g, "'").replace(/\s+/g, ' ').trim();

const MONTHS: Record<string, number> = {};
[
  'january february march april may june july august september october november december',
  'ocak subat mart nisan mayis haziran temmuz agustos eylul ekim kasim aralik',
].forEach((names) => names.split(' ').forEach((n, i) => ((MONTHS[n] = i + 1), (MONTHS[n.slice(0, 3)] = i + 1))));
MONTHS.sept = 9;

// season -> first month; every season spans three months
const SEASONS: Record<string, number> = {
  spring: 3, ilkbahar: 3, summer: 6, yaz: 6, autumn: 9, fall: 9, sonbahar: 9, winter: 12, kis: 12,
};
const SEASON_NAMES = {
  en: {3: 'Spring', 6: 'Summer', 9: 'Autumn', 12: 'Winter'},
  tr: {3: 'İlkbahar', 6: 'Yaz', 9: 'Sonbahar', 12: 'Kış'},
} as const;

const NONE: PhotoDate = {kind: 'none', from: null, to: null, text: null};
const pad = (n: number) => String(n).padStart(2, '0');
const lastDay = (y: number, m: number) => new Date(Date.UTC(y, m, 0)).getUTCDate();
const iso = (y: number, m: number, d: number) => `${y}-${pad(m)}-${pad(d)}`;
const validYear = (y: number) => y >= 1800 && y <= 2100;

type Span = {kind: DateKind; from: string; to: string};

/** A single date, month or year as an inclusive day span; null when it is none of those. */
function parsePart(s: string): Span | null {
  let m: RegExpMatchArray | null;
  const exact = (y: number, mo: number, d: number): Span | null =>
    validYear(y) && mo >= 1 && mo <= 12 && d >= 1 && d <= lastDay(y, mo)
      ? {kind: 'exact', from: iso(y, mo, d), to: iso(y, mo, d)}
      : null;
  const month = (y: number, mo: number): Span | null =>
    validYear(y) && mo >= 1 && mo <= 12
      ? {kind: 'month', from: iso(y, mo, 1), to: iso(y, mo, lastDay(y, mo))}
      : null;
  if ((m = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/))) return exact(+m[1], +m[2], +m[3]);
  if ((m = s.match(/^(\d{1,2})[./](\d{1,2})[./](\d{4})$/))) return exact(+m[3], +m[2], +m[1]); // day first
  if ((m = s.match(/^(\d{4})-(\d{1,2})$/))) return month(+m[1], +m[2]);
  if ((m = s.match(/^(\d{1,2})[./](\d{4})$/))) return month(+m[2], +m[1]);
  if ((m = s.match(/^(\d{4})$/))) return validYear(+m[1]) ? {kind: 'year', from: `${m[1]}-01-01`, to: `${m[1]}-12-31`} : null;
  const name = (w: string) => MONTHS[w.replace(/\.$/, '')];
  if ((m = s.match(/^(\d{1,2}) ([a-z.]+),? (\d{4})$/)) && name(m[2])) return exact(+m[3], name(m[2]), +m[1]);
  if ((m = s.match(/^([a-z.]+) (\d{1,2}),? (\d{4})$/)) && name(m[1])) return exact(+m[3], name(m[1]), +m[2]);
  if ((m = s.match(/^([a-z.]+),? (\d{4})$/)) && name(m[1])) return month(+m[2], name(m[1]));
  return null;
}

function parseSpan(s: string): Span | null {
  let m: RegExpMatchArray | null;
  // "circa 1975" is the range 1973-1977 (two years either side); the backend labels it "circa 1975"
  if ((m = s.match(/^(?:(?:circa|ca\.?|c\.|~|yaklasik)\s*(\d{4})|(\d{4})\s*civari)$/))) {
    const y = +(m[1] ?? m[2]);
    return validYear(y - 2) && validYear(y + 2) ? {kind: 'range', from: `${y - 2}-01-01`, to: `${y + 2}-12-31`} : null;
  }
  if ((m = s.match(/^(\d{4}) ?(spring|summer|autumn|fall|winter|ilkbahar|yaz|sonbahar|kis|ilkbahari|yazi|sonbahari|kisi)$/)))
    return season(+m[1], m[2]);
  if ((m = s.match(/^(spring|summer|autumn|fall|winter|ilkbahar|yaz|sonbahar|kis),? (\d{4})$/))) return season(+m[2], m[1]);
  if ((m = s.match(/^(\d{2}|\d{4})'?(?:s|ler|lar)$/))) {
    const n = +m[1];
    const y = m[1].length === 4 ? n : n >= 30 ? 1900 + n : 2000 + n; // two digits: 30-99 -> 19xx
    return validYear(y) && y % 10 === 0 ? {kind: 'decade', from: `${y}-01-01`, to: `${y + 9}-12-31`} : null;
  }
  // a range needs spaced separators so that ISO dates stay whole; "1970-1975" is the one exception
  const parts = /^\d{4}-\d{4}$/.test(s) ? s.split('-') : s.split(/\s+(?:-|–|—|\.\.|to|ile)\s+|\s?[–—]\s?|\.\./);
  if (parts.length === 2) {
    const [a, b] = parts.map(parsePart);
    return a && b && a.from <= b.to ? {kind: 'range', from: a.from, to: b.to} : null;
  }
  return parts.length === 1 ? parsePart(s) : null;
}

function season(year: number, word: string): Span | null {
  const start = SEASONS[word] ?? SEASONS[word.slice(0, -1)]; // Turkish possessive: yazi = yaz
  if (!validYear(year)) return null;
  // winter is named by the year it ends in: "winter 1976" = Dec 1975 - Feb 1976
  const y = start === 12 ? year - 1 : year;
  const end = (start + 2 - 1) % 12 + 1;
  return {kind: 'season', from: iso(y, start, 1), to: iso(start === 12 ? year : y, end, lastDay(start === 12 ? year : y, end))};
}

/** Parse typed text; empty text is "no date", unrecognised text is null. */
export function parseDate(input: string): PhotoDate | null {
  const text = input.trim();
  if (!text) return NONE;
  const span = parseSpan(fold(text));
  return span && {...span, text};
}

/** Human text for the live preview under the input, in the UI language. */
export function previewDate(d: PhotoDate, locale: 'en' | 'tr'): string {
  if (d.kind === 'none' || !d.from || !d.to) return '';
  const [y, m] = d.from.split('-').map(Number);
  const fmt = (iso: string, o: Intl.DateTimeFormatOptions) =>
    new Intl.DateTimeFormat(locale === 'tr' ? 'tr-TR' : 'en-GB', {timeZone: 'UTC', ...o}).format(new Date(iso));
  switch (d.kind) {
    case 'exact':
      return fmt(d.from, {day: 'numeric', month: 'long', year: 'numeric'});
    case 'month':
      return fmt(d.from, {month: 'long', year: 'numeric'});
    case 'year':
      return String(y);
    case 'decade':
      // Turkish vowel harmony: the tens digit decides ler or lar
      return locale === 'tr' ? `${y}'${[1, 3, 4, 6, 9].includes((y / 10) % 10) ? 'lar' : 'ler'}` : `${y}s`;
    case 'season':
      return `${SEASON_NAMES[locale][m as 3 | 6 | 9 | 12]} ${d.to.slice(0, 4)}`;
    default: {
      // both ends at the same granularity: years, months or days
      const last = (iso: string) => +iso.slice(8) === lastDay(+iso.slice(0, 4), +iso.slice(5, 7));
      const yearly = d.from.slice(5) === '01-01' && d.to.slice(5) === '12-31';
      const monthly = d.from.endsWith('-01') && last(d.to);
      const kind = yearly ? 'year' : monthly ? 'month' : 'exact';
      return `${previewDate({...d, kind, to: d.from}, locale)} – ${previewDate({...d, kind, from: d.to}, locale)}`;
    }
  }
}
