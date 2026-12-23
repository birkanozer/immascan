'use client';
import {useMutation, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useId, useRef, useState} from 'react';
import {api} from '@/lib/api';
import {errorCode} from '@/lib/errors';
import {Err} from '@/components/err';
import type {Discovered, Scanner} from '@/lib/scan';
import {Help} from '@/components/help';

/** "Add by address" button and its dialog, or with `found` an "Add" for a scanner found on the
 * network, its address filled in. A self-signed certificate needs an explicit second step. */
export function AddScanner({onAdded, found}: {onAdded?: (id: string) => void; found?: Discovered}) {
  const t = useTranslations();
  const qc = useQueryClient();
  const id = useId();
  const titleId = `${id}-title`;
  const urlId = `${id}-url`;
  const hintId = `${id}-hint`;
  const dialog = useRef<HTMLDialogElement>(null);
  const [url, setUrl] = useState(found?.url ?? '');
  const add = useMutation({
    mutationFn: (trust: boolean) => api<Scanner>('/scanners', 'POST', {url, allow_self_signed: trust}),
    onSuccess: (s) => {
      dialog.current?.close();
      setUrl(found?.url ?? '');
      void qc.invalidateQueries({queryKey: ['scanners']});
      onAdded?.(s.id);
    },
  });
  const code = add.isError ? errorCode(add.error) : null;
  const untrusted = code === 'scanner_tls_untrusted';

  return (
    <>
      <button
        type="button"
        className="btn"
        aria-label={found ? t('scanners.addFound', {model: found.model}) : undefined}
        onClick={() => dialog.current?.showModal()}
      >
        {found ? t('scanners.add') : t('scan.addByUrl')}
      </button>
      <dialog ref={dialog} aria-labelledby={titleId} onClose={() => add.reset()}>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            add.mutate(false);
          }}
        >
          <h2 id={titleId}>{t('add.title')}</h2>
          <div className="field">
            <div className="label-row">
              <label htmlFor={urlId}>{t('add.url')}</label>
              <Help id={hintId} text={t('add.hint')} />
            </div>
            <input
              id={urlId}
              type="url"
              required
              autoFocus
              value={url}
              placeholder="https://scanner.local/eSCL"
              aria-describedby={hintId}
              onChange={(e) => {
                setUrl(e.target.value);
                if (add.isError) add.reset();
              }}
            />
          </div>
          {untrusted ? (
            <p role="alert">{t('add.untrusted')}</p>
          ) : (
            <Err error={add.error} />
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
