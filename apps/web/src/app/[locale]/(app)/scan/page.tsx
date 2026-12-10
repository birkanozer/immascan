'use client';
import {useTranslations} from 'next-intl';
import {useEffect, useState} from 'react';
import {ImportPanel} from '@/components/import-panel';
import {JobLine} from '@/components/job-line';
import {RecentScans} from '@/components/recent-scans';
import {ScannerPanel} from '@/components/scanner-panel';
import {useJobList} from '@/lib/jobs';
import {type ColourChoice, jobActive} from '@/lib/scan';

/** Scans and imports that were already running when the page opened (you left and came back):
 * their progress shows again, and a finished one refreshes the list below. */
function Resumed() {
  const t = useTranslations();
  const list = useJobList();
  const [resumed, setResumed] = useState<{id: string; scan: boolean}[] | null>(null);
  useEffect(() => {
    if (resumed !== null || !list.data) return;
    const active = list.data.items.filter((j) => (j.kind === 'scan' || j.kind === 'import') && jobActive(j.status));
    // eslint-disable-next-line react-hooks/set-state-in-effect -- one-shot snapshot of what was running on arrival
    setResumed(active.map((j) => ({id: j.id, scan: j.kind === 'scan'})));
  }, [list.data, resumed]);
  return (
    <ul className="jobs">
      {(resumed ?? []).map((j) => (
        <JobLine key={j.id} id={j.id} label={t(j.scan ? 'scan.job' : 'import.title')} />
      ))}
    </ul>
  );
}

export default function Page() {
  const t = useTranslations();
  const [colour, setColour] = useState<ColourChoice>('');
  return (
    <>
      <h1>{t('nav.scan')}</h1>
      <p>{t('scan.tip')}</p>
      <label>
        {t('scan.colour')}
        <select value={colour} onChange={(e) => setColour(e.target.value as ColourChoice)}>
          <option value="">{t('scan.colourFollow')}</option>
          <option value="true">{t('scan.colourOn')}</option>
          <option value="false">{t('scan.colourOff')}</option>
        </select>
      </label>
      <p>
        <small>{t('scan.colourHelp')}</small>
      </p>
      <Resumed />
      <div className="cols">
        <ScannerPanel colour={colour} />
        <ImportPanel colour={colour} />
      </div>
      <RecentScans />
    </>
  );
}
