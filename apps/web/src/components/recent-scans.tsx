'use client';
import {useQuery} from '@tanstack/react-query';
import {useFormatter, useTranslations} from 'next-intl';
import {Err} from '@/components/err';
import {Link} from '@/i18n/navigation';
import {api} from '@/lib/api';
import type {ScanRow} from '@/lib/scan';
import {pathLabelKey} from '@/lib/scanner-paths';

export function RecentScans() {
  const t = useTranslations();
  const format = useFormatter();
  const scans = useQuery({queryKey: ['scans'], queryFn: () => api<{items: ScanRow[]}>('/scans?limit=12')});
  const items = scans.data?.items;

  return (
    <section aria-labelledby="recent-title">
      <h2 id="recent-title">{t('recent.title')}</h2>
      <Err error={scans.error} />
      {items && items.length === 0 && <p>{t('recent.empty')}</p>}
      <ul className="scans">
        {items?.map((s) => {
          const name = s.original_name ?? format.dateTime(new Date(s.created_at), {dateStyle: 'medium', timeStyle: 'short'});
          const way = pathLabelKey(s.path_label);
          const instead = pathLabelKey(s.fallback_from);
          return (
            <li key={s.id}>
              {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served JPEG */}
              <img src={`/api/scans/${s.id}/preview`} alt={t('recent.previewAlt', {name})} loading="lazy" />
              <span>{name}</span>
              <small>
                {t(`recent.source.${s.source}`)} · {t('recent.size', {width: s.width, height: s.height})}
              </small>
              <small>
                {way && `${t(way)} · `}
                {s.file_format.toUpperCase()}
                {way && instead && s.fallback_from !== s.path_label && ` · ${t('recent.instead', {way: t(instead)})}`}
              </small>
              <Link href={{pathname: '/split', query: {scan: s.id}}}>{t('recent.split')}</Link>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
