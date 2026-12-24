'use client';
import {useTranslations} from 'next-intl';
import {useConfirm} from '@/components/confirm';
import {Err} from '@/components/err';
import {api, batchIds} from '@/lib/api';
import {useApi} from '@/lib/geo';

/** Delete photos and videos (`videos` of them) for good, after a confirm; all or nothing (the API refuses the lot). `onDone` runs
 * as soon as the API has deleted them, before the lists refetch, so the caller can move on. */
export function PhotoDelete({ids, videos = 0, onDone}: {ids: string[]; videos?: number; onDone?: () => void}) {
  const t = useTranslations('albums');
  const confirm = useConfirm();
  const values = {count: ids.length, kind: videos === 0 ? 'photo' : videos === ids.length ? 'video' : 'both'};
  const del = useApi(
    async () => {
      await api('/photos/delete', 'POST', batchIds(ids));
      onDone?.();
    },
    'photos',
    'albums',
  );
  return (
    <div className="row">
      {confirm.dialog}
      <button
        type="button"
        className="btn danger"
        disabled={del.isPending || ids.length === 0}
        onClick={() =>
          confirm.ask(t('confirmDeletePhoto', values), () => del.mutate(undefined), t('deletePhoto', values))
        }
      >
        {t('deletePhoto', values)}
      </button>
      <Err error={del.error} />
    </div>
  );
}
