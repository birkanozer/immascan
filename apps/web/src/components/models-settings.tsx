'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {ConfirmDialog, confirmDialog} from 'primereact/confirmdialog';
import {useId, useState} from 'react';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {canDownloadAgain, showLicence} from '@/lib/models';
import {Help} from '@/components/help';

type Model = {
  id: string;
  kind: string;
  location: 'builtin' | 'runner';
  url: string | null;
  licence: string | null;
  healthy: boolean;
  ready: boolean;
  state: string | null;
  active: boolean;
  licence_text: string | null;
  licence_url: string | null;
  licence_sha256: string | null;
  error: string | null;
  progress: number | null;
  packs: string[];
  compose: boolean;
  accepted: boolean | null;
};
type Models = {models: Model[]; embedder: string; pending: number; reembedding: boolean; default_runner: string | null};

const UPGRADE_NOTE = 'https://github.com/birkanozer/immascan#upgrading-from-the-old-runner-block';
const busy = (m: Model) => m.state === 'starting' || m.state === 'downloading';

/** Settings > Models: built-ins, runners (URL, health, licence), the active embedder, and the
 * licence a runner waits for, with "Accept and download". */
export function ModelsSettings() {
  const t = useTranslations('models');
  const te = useTranslations();
  const qc = useQueryClient();
  const id = useId();
  const urlId = `${id}-url`;
  const urlHelpId = `${id}-url-help`;
  const [url, setUrl] = useState('');
  const data = useQuery({
    queryKey: ['models'],
    queryFn: () => api<Models>('/models'),
    // only while a job runs or a runner downloads
    refetchInterval: (q) => (q.state.data?.reembedding || q.state.data?.models.some(busy) ? 2000 : false),
  });
  const refresh = () => qc.invalidateQueries({queryKey: ['models']});
  const add = useMutation({
    mutationFn: () => api('/models', 'POST', {url}),
    onSuccess: () => {
      setUrl('');
      return refresh();
    },
  });
  const remove = useMutation({mutationFn: (id: string) => api(`/models/${id}`, 'DELETE'), onSuccess: refresh});
  const activate = useMutation({
    mutationFn: (id: string) => api('/settings/embedder', 'PUT', {model_id: id}),
    onSuccess: refresh,
  });
  const accept = useMutation({
    mutationFn: (m: Model) => api(`/models/${m.id}/accept`, 'POST', {licence_sha256: m.licence_sha256}),
    onSuccess: refresh,
    onError: refresh, // licence_changed: show the runner's current text
  });
  const pack = useMutation({
    mutationFn: ([m, to]: [Model, string]) => api(`/models/${m.id}/pack`, 'PUT', {model_id: to}),
    onSuccess: refresh,
  });
  const drop = useMutation({mutationFn: (m: Model) => api(`/models/${m.id}/weights`, 'DELETE'), onSuccess: refresh});
  const error = data.error ?? add.error ?? remove.error ?? activate.error ?? accept.error ?? pack.error ?? drop.error;
  const packName = (id: string) => (t.has(`packs.${id}`) ? t(`packs.${id}`) : id);
  const waiting = data.data?.models.filter(showLicence) ?? [];
  const state = (m: Model) => (m.location === 'runner' && !m.healthy ? 'unreachable' : (m.state ?? 'unknown'));

  return (
    <section>
      <ConfirmDialog group="models" />
      <h2>{t('title')}</h2>
      {data.data && (
        <div className="scroll" role="region" tabIndex={0} aria-label={t('title')}>
          <table>
            <thead>
              <tr>
                <th>{t('model')}</th>
                <th>{t('kind')}</th>
                <th>{t('licence')}</th>
                <th>{t('status')}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {data.data.models.map((m) => (
                <tr key={m.id}>
                  <td>
                    {m.id}
                    {m.url && <small> {m.url}</small>}
                  </td>
                  <td>{m.kind}</td>
                  <td>{m.licence}</td>
                  <td>
                    {t(`states.${state(m)}`)}
                    {m.healthy && m.state === 'downloading' && m.progress !== null && (
                      <>
                        {' '}
                        <progress value={m.progress} max={1} aria-label={t('progress', {model: m.id})} /> {Math.round(m.progress * 100)} %
                      </>
                    )}
                    {m.healthy && m.state === 'error' && m.error && <small> {te(errorKey(m.error))}</small>}
                  </td>
                  <td>
                    {m.kind === 'embed' && (
                      <label>
                        <input
                          type="radio"
                          name="embedder"
                          checked={m.active}
                          disabled={!m.ready || activate.isPending}
                          onChange={() => activate.mutate(m.id)}
                        />{' '}
                        {t('active')}
                      </label>
                    )}
                    {m.compose && m.healthy && m.packs.length > 1 && (
                      <label>
                        {t('pack')}{' '}
                        <select value={m.id} disabled={busy(m) || pack.isPending} onChange={(e) => pack.mutate([m, e.target.value])}>
                          {m.packs.map((p) => (
                            <option key={p} value={p}>
                              {packName(p)}
                            </option>
                          ))}
                        </select>
                      </label>
                    )}
                    {m.compose && canDownloadAgain(m) && (
                      <button type="button" className="btn" disabled={accept.isPending} onClick={() => accept.mutate(m)}>
                        {t('downloadAgain')}
                      </button>
                    )}
                    {m.compose && m.healthy && (m.ready || m.state === 'error') && (
                      <button
                        type="button"
                        className="btn"
                        disabled={m.active || drop.isPending}
                        title={m.active ? t('removeWeightsActive') : undefined}
                        onClick={() =>
                          confirmDialog({
                            group: 'models',
                            message: t('removeWeightsConfirm', {model: m.id}),
                            acceptLabel: te('app.confirm'),
                            rejectLabel: te('app.cancel'),
                            acceptClassName: 'p-button-danger',
                            accept: () => drop.mutate(m),
                          })
                        }
                      >
                        {t('removeWeights')}
                      </button>
                    )}
                    {m.location === 'runner' && !m.compose && (
                      <button type="button" className="btn" disabled={m.active} onClick={() => remove.mutate(m.id)}>
                        {t('remove')}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data.data?.reembedding && <p role="status">{t('reembedding', {count: data.data.pending})}</p>}
      {data.data && !data.data.reembedding && data.data.pending > 0 && (
        <p>
          {t('unembedded', {count: data.data.pending})}{' '}
          <button type="button" className="btn" disabled={activate.isPending} onClick={() => activate.mutate(data.data.embedder)}>
            {t('retry')}
          </button>
        </p>
      )}
      {data.data?.default_runner && (
        <p role="alert">
          {te(errorKey(data.data.default_runner))}{' '}
          {data.data.default_runner === 'runner_key_missing' && (
            <a href={UPGRADE_NOTE} target="_blank" rel="noopener noreferrer">
              {t('upgradeNote')}
            </a>
          )}
        </p>
      )}
      {waiting.map((m) => (
        <section key={m.id} aria-labelledby={`licence-${m.id}`}>
          <h3 id={`licence-${m.id}`}>{t('licenceTitle', {model: m.id})}</h3>
          {/* scrolls when long: focusable so the keyboard can scroll it */}
          <blockquote className="licence-text" tabIndex={0} aria-labelledby={`licence-${m.id}`}>
            {m.licence_text}
          </blockquote>
          {m.licence_url && (
            <p>
              <a href={m.licence_url} target="_blank" rel="noopener noreferrer">
                {t('licenceSource')}
              </a>
            </p>
          )}
          {m.compose ? (
            <>
              <p>{t('licenceHint')}</p>
              <button type="button" className="btn" disabled={accept.isPending} onClick={() => accept.mutate(m)}>
                {t('accept')}
              </button>
            </>
          ) : (
            <p>{te('errors.runner_unauthorized')}</p> // a runner elsewhere: accepted on that host
          )}
        </section>
      ))}
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          add.mutate();
        }}
      >
        <div className="field">
          <div className="label-row">
            <label htmlFor={urlId}>{t('runnerUrl')}</label>
            <Help id={urlHelpId} text={t('runnerUrlHelp')} />
          </div>
          <input
            id={urlId}
            type="url"
            value={url}
            aria-describedby={urlHelpId}
            onChange={(e) => setUrl(e.target.value)}
            required
            placeholder="http://HOST-IP:8471"
          />
        </div>
        <button type="submit" className="btn" disabled={add.isPending}>
          {t('addRunner')}
        </button>
      </form>
      {error && <p role="alert">{te(errorKey(errorCode(error)))}</p>}
    </section>
  );
}
