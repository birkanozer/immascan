'use client';
import {useTranslations} from 'next-intl';
import {Link} from '@/i18n/navigation';
import {useJobList} from '@/lib/jobs';
import {jobActive} from '@/lib/scan';

/** Header indicator on every page: how many jobs are running (a scan keeps running while you
 * move around) and a link to the Jobs screen. Nothing when idle. */
export function HeaderJobs() {
  const t = useTranslations('header');
  const active = (useJobList().data?.items ?? []).filter((j) => jobActive(j.status));
  if (!active.length) return null;
  const scanning = active.some((j) => j.kind === 'scan');
  return (
    <Link href="/jobs" className="jobs-pill" role="status">
      {/* no value: progress only jumps from 0 to 1 */}
      <progress aria-hidden="true" />{' '}
      {scanning ? t('scanning') : t('running', {count: active.length})}
      {scanning && active.length > 1 ? <> · {t('running', {count: active.length})}</> : null}
    </Link>
  );
}
