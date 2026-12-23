'use client';
import {useTranslations} from 'next-intl';
import {useConfirm} from '@/components/confirm';
import {Err} from '@/components/err';
import {api, batchIds} from '@/lib/api';
import {useApi} from '@/lib/geo';

/** Delete photos for good, after a confirm; all or nothing (the API refuses the lot). `onDone` runs
 * as soon as the API has deleted them, before the lists refetch, so the caller can move on. */
export function PhotoDelete({ids, onDone}: {ids: string[]; onDone?: () => void}) {
  const t = useTranslations('albums');
  const confirm = useConfirm();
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
          confirm.ask(t('confirmDeletePhoto', {count: ids.length}), () => del.mutate(undefined), t('deletePhoto', {count: ids.length}))
        }
      >
        {t('deletePhoto', {count: ids.length})}
      </button>
      <Err error={del.error} />
    </div>
  );
}
