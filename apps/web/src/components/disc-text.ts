import {useFormatter, useTranslations} from 'next-intl';
import {type Agent, type Disc, type Drive, remainingTime, sizeUnit} from '@/lib/discs';

/** The disc screens' names, sizes, shares and times in the user's language. */
export function useDiscText() {
  const t = useTranslations('discs');
  const tp = useTranslations('discs.photos');
  const format = useFormatter();
  const one = {maximumFractionDigits: 1} as const;
  return {
    name: (d: Disc) => d.label || t('unnamed'),
    agent: (a: Agent) => (a.builtin ? t('server') : a.name),
    drive: (a: Agent, d: Drive) => `${a.builtin ? t('server') : a.name} – ${d.model}`,
    size: (bytes: number) => {
      const {value, unit} = sizeUnit(bytes);
      return format.number(value, {style: 'unit', unit, ...one});
    },
    speed: (bytes: number) => format.number(bytes / 1e6, {style: 'unit', unit: 'megabyte-per-second', ...one}),
    share: (v: number) => format.number(v, {style: 'percent', ...one}),
    count: (n: number) => format.number(n),
    /** Values for a sentence about `{things}`: "6 photos", "2 videos" or "6 photos and 2 videos"; `kind` picks a word, `count` the verb. */
    things: (photos: number, videos: number) => ({
      things: tp('things', {photos, videos, both: String(photos > 0 && videos > 0)}),
      count: photos + videos,
      kind: videos === 0 ? 'photos' : photos === 0 ? 'videos' : 'both',
    }),
    date: (iso: string) => format.dateTime(new Date(iso), {dateStyle: 'long'}),
    when: (iso: string) => format.dateTime(new Date(iso), {dateStyle: 'medium', timeStyle: 'short'}),
    /** "18 min" or "2 hr"; null while the speed is not known */
    left: (d: Disc) => {
      const s = remainingTime(d);
      if (s === null) return null;
      const min = Math.max(1, Math.ceil(s / 60));
      return min < 90
        ? format.number(min, {style: 'unit', unit: 'minute'})
        : format.number(min / 60, {style: 'unit', unit: 'hour', ...one});
    },
  };
}
