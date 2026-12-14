'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useState} from 'react';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';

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
};
type Models = {models: Model[]; embedder: string; pending: number; reembedding: boolean};

/** Settings > Models: built-ins, runners (URL, health, licence), the active embedder. */
export function ModelsSettings() {
  const t = useTranslations('models');
  const te = useTranslations();
  const qc = useQueryClient();
  const [url, setUrl] = useState('');
  const data = useQuery({
    queryKey: ['models'],
    queryFn: () => api<Models>('/models'),
    refetchInterval: (q) => (q.state.data?.reembedding ? 2000 : false), // only while the job runs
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
  const error = data.error ?? add.error ?? remove.error ?? activate.error;
  const state = (m: Model) => (m.location === 'runner' && !m.healthy ? 'unreachable' : (m.state ?? 'unknown'));

  return (
    <section>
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
                  <td>{t(`states.${state(m)}`)}</td>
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
                    {m.location === 'runner' && (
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
      {data.data?.models.some((m) => m.state === 'licence_required') && <p>{t('licenceHint')}</p>}
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          add.mutate();
        }}
      >
        <label>
          {t('runnerUrl')}
          <input type="url" value={url} onChange={(e) => setUrl(e.target.value)} required placeholder="http://model-insightface:8471" />
        </label>
        <p>
          <small>{t('runnerUrlHelp')}</small>
        </p>
        <button type="submit" className="btn" disabled={add.isPending}>
          {t('addRunner')}
        </button>
      </form>
      {error && <p role="alert">{te(errorKey(errorCode(error)))}</p>}
    </section>
  );
}
