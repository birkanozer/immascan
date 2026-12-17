'use client';
import {useTranslations} from 'next-intl';
import {useState} from 'react';
import {useAlbumName} from '@/components/album-picker';
import {useAlbums} from '@/lib/albums';
import {api, batchIds} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {useApi} from '@/lib/geo';

/** Move photos (ready ones too, not exported ones) to another album. Date and place that came from the old album are
 * swapped for the new one's; values entered on a photo stay; nothing is processed again. */
export function AlbumMove({ids, current}: {ids: string[]; current?: string}) {
  const t = useTranslations('albums');
  const te = useTranslations();
  const name = useAlbumName();
  const albums = useAlbums();
  const [target, setTarget] = useState<string | null>(null);
  const move = useApi((to: string) => api(`/albums/${to}/photos`, 'POST', batchIds(ids)), 'photos', 'albums');
  const list = albums.data ?? [];
  const chosen = target ?? current ?? list[0]?.id ?? '';
  return (
    <div className="row">
      <label>
        {ids.length > 1 ? t('moveMany', {count: ids.length}) : t('album')}
        <select value={chosen} onChange={(e) => setTarget(e.target.value)}>
          {list.map((a) => (
            <option key={a.id} value={a.id}>
              {name(a)}
            </option>
          ))}
        </select>
      </label>
      <button type="button" className="btn" disabled={move.isPending || !chosen || chosen === current} onClick={() => move.mutate(chosen, {onSuccess: () => setTarget(null)})}>
        {t('move')}
      </button>
      {move.isError && <p role="alert">{te(errorKey(errorCode(move.error)))}</p>}
    </div>
  );
}
