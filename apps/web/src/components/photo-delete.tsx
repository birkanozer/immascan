'use client';
import {useTranslations} from 'next-intl';
import {ConfirmDialog, confirmDialog} from 'primereact/confirmdialog';
import {useId} from 'react';
import {api, batchIds} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {useApi} from '@/lib/geo';

/** Delete photos for good, after a confirm; all or nothing (the API refuses the lot). `onDone` runs
 * as soon as the API has deleted them, before the lists refetch, so the caller can move on. */
export function PhotoDelete({ids, onDone}: {ids: string[]; onDone?: () => void}) {
  const t = useTranslations('albums');
  const te = useTranslations();
  const group = useId();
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
      <ConfirmDialog group={group} />
      <button
        type="button"
        className="btn"
        disabled={del.isPending || ids.length === 0}
        onClick={() =>
          confirmDialog({
            group,
            header: t('deletePhoto', {count: ids.length}),
            defaultFocus: 'reject', // Enter must not delete for good
            message: t('confirmDeletePhoto', {count: ids.length}),
            acceptLabel: te('app.confirm'),
            rejectLabel: te('app.cancel'),
            acceptClassName: 'p-button-danger',
            accept: () => del.mutate(undefined),
          })
        }
      >
        {t('deletePhoto', {count: ids.length})}
      </button>
      {del.isError && <p role="alert">{te(errorKey(errorCode(del.error)))}</p>}
    </div>
  );
}
