'use client';
import {useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useId, useRef, useState} from 'react';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {useApi} from '@/lib/geo';
import type {Scanner} from '@/lib/scan';

/** "These are the same scanner" button and its dialog: merge `scanner` with one of the other
 * scanners (those of the same model first), keeping the name and defaults of the one picked. */
export function MergeScanner({scanner, others}: {scanner: Scanner; others: Scanner[]}) {
  const qc = useQueryClient();
  const tr = useTranslations();
  const t = useTranslations('scanners');
  const id = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const [otherId, setOtherId] = useState('');
  const [keep, setKeep] = useState<'this' | 'other'>('this');
  const other = others.find((o) => o.id === otherId) ?? others[0];
  // closes when the merge is done, not when the refreshed lists are back (the detected-devices list can take seconds)
  const merge = useApi(
    async () => {
      await api(`/scanners/${scanner.id}/merge`, 'POST', {other: other?.id, keep});
      dialog.current?.close();
    },
    'scanners',
    'options',
    'albums',
  );

  return (
    <>
      <button type="button" className="btn" onClick={() => dialog.current?.showModal()}>
        {t('same')}
      </button>
      <dialog ref={dialog} aria-labelledby={`${id}-title`} onClose={() => merge.reset()}>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            merge.mutate(undefined);
          }}
        >
          <h2 id={`${id}-title`}>{t('sameTitle')}</h2>
          <small className="hint">{t('sameHint')}</small>
          {others.length > 1 && (
            <label>
              {t('sameOther')}
              <select value={other?.id} onChange={(e) => setOtherId(e.target.value)}>
                {others.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.model ? `${o.name} · ${o.model}` : o.name}
                  </option>
                ))}
              </select>
            </label>
          )}
          <fieldset>
            <legend>{t('sameKeep')}</legend>
            <label>
              <input type="radio" name={`${id}-keep`} checked={keep === 'this'} onChange={() => setKeep('this')} />{' '}
              {t('keepThis', {name: scanner.name})}
            </label>
            <label>
              <input type="radio" name={`${id}-keep`} checked={keep === 'other'} onChange={() => setKeep('other')} /> {t('keepOther', {name: other?.name ?? ''})}
            </label>
          </fieldset>
          {merge.isError && <p role="alert">{tr(errorKey(errorCode(merge.error)))}</p>}
          <div className="row">
            <button type="submit" className="btn primary" disabled={merge.isPending || !other}>
              {t('merge')}
            </button>
            <button type="button" className="btn" onClick={() => dialog.current?.close()}>
              {tr('app.cancel')}
            </button>
          </div>
        </form>
      </dialog>
    </>
  );
}
