'use client';
import {useMutation, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {Button} from 'primereact/button';
import {ConfirmDialog, confirmDialog} from 'primereact/confirmdialog';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';

/** Settings danger zone: erase every face sample, crop and vector (05-compliance). */
export function FaceDataSettings() {
  const t = useTranslations('faceData');
  const te = useTranslations();
  const qc = useQueryClient();
  const wipe = useMutation({
    mutationFn: () => api('/faces-data', 'DELETE'),
    onSuccess: () => qc.invalidateQueries(),
  });
  return (
    <section>
      <ConfirmDialog group="facedata" />
      <h2>{t('title')}</h2>
      <p>{t('text')}</p>
      <Button
        type="button"
        severity="danger"
        label={t('delete')}
        loading={wipe.isPending}
        onClick={() =>
          confirmDialog({
            group: 'facedata',
            message: t('confirm'),
            acceptLabel: te('app.confirm'),
            rejectLabel: te('app.cancel'),
            acceptClassName: 'p-button-danger',
            accept: () => wipe.mutate(),
          })
        }
      />
      {wipe.isSuccess && <p role="status">{t('done')}</p>}
      {wipe.error && <p role="alert">{te(errorKey(errorCode(wipe.error)))}</p>}
    </section>
  );
}
