'use client';
import {useMutation, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useConfirm} from '@/components/confirm';
import {Err} from '@/components/err';
import {api} from '@/lib/api';

/** Settings danger zone: erase every face sample, crop and vector (05-compliance). */
export function FaceDataSettings() {
  const t = useTranslations('faceData');
  const confirm = useConfirm();
  const qc = useQueryClient();
  const wipe = useMutation({
    mutationFn: () => api('/faces-data', 'DELETE'),
    onSuccess: () => qc.invalidateQueries(),
  });
  return (
    <section>
      {confirm.dialog}
      <h2>{t('title')}</h2>
      <p>{t('text')}</p>
      <button type="button" className="btn danger" disabled={wipe.isPending} onClick={() => confirm.ask(t('confirm'), () => wipe.mutate())}>
        {t('delete')}
      </button>
      {wipe.isSuccess && <p role="status">{t('done')}</p>}
      <Err error={wipe.error} />
    </section>
  );
}
