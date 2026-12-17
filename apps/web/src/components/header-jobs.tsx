'use client';
import {useTranslations} from 'next-intl';
import {Link} from '@/i18n/navigation';
import {useJobList} from '@/lib/jobs';
import {jobActive, workerMissing} from '@/lib/scan';

/** Header indicator on every page: how many jobs are running (a scan keeps running while you
 * move around), whether they wait for a worker container that is down, and a link to the Jobs
 * screen. Nothing when idle. */
export function HeaderJobs() {
  const t = useTranslations('header');
  const list = useJobList().data;
  const active = (list?.items ?? []).filter((j) => jobActive(j.status));
  if (!active.length) return null;
  const scanning = active.some((j) => j.kind === 'scan');
  const stuck = workerMissing(list?.worker ?? null, active);
  return (
    <Link href="/jobs" className="jobs-pill">
      <progress aria-hidden="true" />{' '}
      {/* the live region inside the link: as the link's own role, the link lost its name (axe link-name) */}
      <span role="status">
        {scanning ? t('scanning') : t('running', {count: active.length})}
        {scanning && active.length > 1 ? <> · {t('running', {count: active.length})}</> : null}
        {stuck ? <> · {t('workerDown')}</> : null}
      </span>
    </Link>
  );
}
