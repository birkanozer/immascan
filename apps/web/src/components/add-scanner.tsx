'use client';
import {useMutation, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useRef, useState} from 'react';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import type {Scanner} from '@/lib/scan';

/** "Add by address" button and its dialog. A self-signed certificate needs an explicit second step. */
export function AddScanner({onAdded}: {onAdded?: (id: string) => void}) {
  const t = useTranslations();
  const qc = useQueryClient();
  const dialog = useRef<HTMLDialogElement>(null);
  const [url, setUrl] = useState('');
  const add = useMutation({
    mutationFn: (trust: boolean) => api<Scanner>('/scanners', 'POST', {url, allow_self_signed: trust}),
    onSuccess: (s) => {
      dialog.current?.close();
      setUrl('');
      void qc.invalidateQueries({queryKey: ['scanners']});
      onAdded?.(s.id);
    },
  });
  const code = add.isError ? errorCode(add.error) : null;
  const untrusted = code === 'scanner_tls_untrusted';

  return (
    <>
      <button type="button" className="btn" onClick={() => dialog.current?.showModal()}>
        {t('scan.addByUrl')}
      </button>
      <dialog ref={dialog} aria-labelledby="add-title" onClose={() => add.reset()}>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            add.mutate(false);
          }}
        >
          <h2 id="add-title">{t('add.title')}</h2>
          <label>
            {t('add.url')}
            <input
              type="url"
              required
              autoFocus
              value={url}
              placeholder="https://scanner.local/eSCL"
              aria-describedby="add-hint"
              onChange={(e) => {
                setUrl(e.target.value);
                if (add.isError) add.reset();
              }}
            />
          </label>
          <small id="add-hint">{t('add.hint')}</small>
          {untrusted ? (
            <p role="alert">{t('add.untrusted')}</p>
          ) : (
            code && <p role="alert">{t(errorKey(code))}</p>
          )}
          <div className="row">
            {untrusted ? (
              <button type="button" className="btn primary" disabled={add.isPending} onClick={() => add.mutate(true)}>
                {t('add.trust')}
              </button>
            ) : (
              <button type="submit" className="btn primary" disabled={add.isPending}>
                {t('add.submit')}
              </button>
            )}
            <button type="button" className="btn" onClick={() => dialog.current?.close()}>
              {t('add.cancel')}
            </button>
          </div>
        </form>
      </dialog>
    </>
  );
}
