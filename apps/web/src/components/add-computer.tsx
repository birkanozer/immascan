'use client';
import {useMutation, useQuery} from '@tanstack/react-query';
import {useFormatter, useTranslations} from 'next-intl';
import {useEffect, useId, useRef, useState} from 'react';
import {Err} from '@/components/err';
import {api} from '@/lib/api';
import {type Agent, HTTPS_HELP, pairAddress, RELEASES} from '@/lib/discs';

type Agents = {items: Agent[]};
const CODE_MS = 10 * 60_000; // how long the server takes a code; counted here, so a wrong clock on this device does not matter

/** "Add a computer": a dialog with the address and code that pair the disc reader program with this server.
 * Each opening asks for a new code (single use, ten minutes). It says when the computer is there. */
export function AddComputer({primary}: {primary?: boolean}) {
  const t = useTranslations('discReaders');
  const format = useFormatter();
  const titleId = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const [expired, setExpired] = useState(false);
  const code = useMutation({
    mutationFn: async () => {
      const known = (await api<Agents>('/agents')).items.map((a) => a.id);
      return {known, ...(await api<{code: string; expires_at: string}>('/agents/code', 'POST'))};
    },
    onMutate: () => setExpired(false),
  });
  const agents = useQuery({queryKey: ['agents'], queryFn: () => api<Agents>('/agents'), enabled: code.isSuccess, refetchInterval: 2000});
  const added = code.data && agents.data?.items.find((a) => !a.builtin && !code.data.known.includes(a.id));
  useEffect(() => {
    if (!code.data) return;
    const timer = setTimeout(() => setExpired(true), CODE_MS);
    return () => clearTimeout(timer);
  }, [code.data]);
  const link = (href: string) =>
    function DialogLink(chunks: React.ReactNode) {
      return (
        <a href={href} target="_blank" rel="noopener noreferrer">
          {chunks}
        </a>
      );
    };
  const mono = (chunks: React.ReactNode) => <code>{chunks}</code>;
  const copied = (label: string, value?: string) => (
    <label>
      {label}
      <input readOnly aria-busy={code.isPending} value={value ?? '…'} onFocus={(e) => e.currentTarget.select()} />
    </label>
  );
  // only read once there is a code, so never while the page is built
  const to = code.data && pairAddress(window.location, t('serverAddress'));
  return (
    <>
      <button
        type="button"
        className={primary ? 'btn primary' : 'btn'}
        onClick={() => {
          code.mutate();
          dialog.current?.showModal();
        }}
      >
        {t('add')}
      </button>
      <dialog ref={dialog} aria-labelledby={titleId} onClose={() => code.reset()}>
        <h2 id={titleId}>{t('add')}</h2>
        <p>{t.rich('addStep1', {link: link(RELEASES)})}</p>
        {!added && !expired && (
          <>
            <p>{t('addStep2')}</p>
            {copied(t('address'), to?.address)}
            {copied(t('code'), code.data?.code)}
            {to?.loopback && <p>{t('loopbackHelp', {placeholder: t('serverAddress')})}</p>}
            <p>{t('linuxStep')}</p>
            <textarea
              className="command"
              readOnly
              rows={3}
              aria-label={t('command')}
              aria-busy={code.isPending}
              value={to ? `immascan-ripper pair ${to.address} ${code.data?.code}` : '…'}
              onFocus={(e) => e.currentTarget.select()}
            />
            {to?.https && <p>{t.rich('caHelp', {code: mono, link: link(HTTPS_HELP)})}</p>}
          </>
        )}
        <p role="status">
          {added
            ? t('connected', {name: added.name})
            : expired
              ? t('expired')
              : code.data && t('expires', {time: format.dateTime(new Date(code.data.expires_at), {timeStyle: 'short'})})}
        </p>
        <p>{t.rich('addStep3', {code: mono})}</p>
        <Err error={code.error} />
        <div className="row">
          <button type="button" className="btn" disabled={code.isPending} onClick={() => code.mutate()}>
            {t('newCode')}
          </button>
          <button type="button" className="btn" onClick={() => dialog.current?.close()}>
            {t('close')}
          </button>
        </div>
      </dialog>
    </>
  );
}
