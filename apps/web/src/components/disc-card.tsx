'use client';
import {useTranslations} from 'next-intl';
import {useDiscText} from '@/components/disc-text';
import {Link} from '@/i18n/navigation';
import {type Agent, type Disc, discStatus, goodShare, readShare} from '@/lib/discs';

export function DiscChip({disc}: {disc: Disc}) {
  const t = useTranslations('discs');
  const text = useDiscText();
  return <span className="chip">{t(`status.${discStatus(disc)}`, {share: text.share(readShare(disc))})}</span>;
}

/** The drive that reads the disc now, by name. */
export function useReader(disc: Disc, agents: Agent[]): string | null {
  const text = useDiscText();
  const agent = agents.find((a) => a.id === disc.progress?.agent_id);
  const drive = agent?.drives.find((d) => d.id === disc.progress?.drive);
  return agent && drive ? text.drive(agent, drive) : null;
}

/** One disc in the "Read discs" list. */
export function DiscCard({disc, agents}: {disc: Disc; agents: Agent[]}) {
  const t = useTranslations('discs');
  const text = useDiscText();
  const reader = useReader(disc, agents);
  const left = text.left(disc);
  const facts = disc.progress
    ? [reader, disc.progress.pass && t('pass', {pass: disc.progress.pass}), left && t('left', {time: left})]
    : [
        disc.last_read_at && text.date(disc.last_read_at),
        disc.good_bytes < disc.bytes && t('share', {share: text.share(goodShare(disc))}),
        (['photo', 'video', 'other'] as const)
          .filter((k) => disc.counts[k] > 0)
          .map((k) => t(`count.${k}`, {count: disc.counts[k], n: text.count(disc.counts[k])}))
          .join(', '),
      ];
  return (
    <li className="panel">
      <div className="head">
        <h3>
          <Link href={{pathname: '/discs', query: {id: disc.id}}}>{text.name(disc)}</Link> · {text.size(disc.bytes)}
        </h3>
        <DiscChip disc={disc} />
      </div>
      {disc.state === 'reading' && <progress value={readShare(disc)} max={1} aria-label={text.name(disc)} />}
      <p className="hint">{facts.filter(Boolean).join(' · ')}</p>
    </li>
  );
}
