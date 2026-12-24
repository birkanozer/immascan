'use client';
import {useSearchParams} from 'next/navigation';
import {useTranslations} from 'next-intl';
import {Suspense} from 'react';
import {DiscCard} from '@/components/disc-card';
import {DiscDrives} from '@/components/disc-drive';
import {DiscsPhotos} from '@/components/disc-photos';
import {useDiscText} from '@/components/disc-text';
import {DiscView} from '@/components/disc-view';
import {Err} from '@/components/err';
import {Link} from '@/i18n/navigation';
import {useDiscs} from '@/lib/discs';

export default function Page() {
  return (
    <Suspense>
      <Discs />
    </Suspense>
  );
}

/** The drives and every disc read so far, or with `?id=` one disc. */
function Discs() {
  const t = useTranslations('discs');
  const te = useTranslations();
  const text = useDiscText();
  const id = useSearchParams().get('id');
  const {data, error, isPending} = useDiscs();
  const disc = data?.discs.find((d) => d.id === id);
  const read = data?.discs.filter((d) => d.state !== 'new') ?? [];
  if (id)
    return (
      <>
        <p>
          <Link href="/discs">← {t('back')}</Link>
        </p>
        <Err error={error} />
        {isPending && <p aria-busy="true">{te('app.loading')}</p>}
        {data && (disc ? <DiscView key={disc.id} disc={disc} agents={data.agents} /> : <p>{t('notFound')}</p>)}
      </>
    );
  return (
    <>
      <h1>{t('title')}</h1>
      <p>{t('intro')}</p>
      <Err error={error} />
      {isPending && <p aria-busy="true">{te('app.loading')}</p>}
      {data && (
        <>
          <DiscDrives agents={data.agents} discs={data.discs} />
          {read.length > 0 && <DiscsPhotos discs={read} />}
          <section aria-labelledby="history-h">
            <h2 id="history-h">{t('history')}</h2>
            {read.length ? (
              <>
                <p className="hint">{t('historyHelp')}</p>
                <ul className="discs">
                  {read.map((d) => (
                    <DiscCard key={d.id} disc={d} agents={data.agents} />
                  ))}
                </ul>
              </>
            ) : (
              <p>{t('historyEmpty')}</p>
            )}
            <p className="hint">{t('space', {free: text.size(data.free_bytes), images: text.size(data.images_bytes)})}</p>
          </section>
        </>
      )}
    </>
  );
}
