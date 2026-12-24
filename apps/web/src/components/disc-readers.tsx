'use client';
import {useQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useState} from 'react';
import {AddComputer} from '@/components/add-computer';
import {useConfirm} from '@/components/confirm';
import {OutdatedHelp} from '@/components/disc-drive';
import {useDiscText} from '@/components/disc-text';
import {Err} from '@/components/err';
import {Help} from '@/components/help';
import {api} from '@/lib/api';
import {type Agent, RELEASES, shown} from '@/lib/discs';
import {useApi} from '@/lib/geo';

/** One computer: its state, its name, and removing it. The server's own reader has only a state. */
function ReaderCard({agent}: {agent: Agent}) {
  const t = useTranslations('discReaders');
  const td = useTranslations('discs');
  const text = useDiscText();
  const confirm = useConfirm();
  const [name, setName] = useState(agent.name);
  const save = useApi(() => api(`/agents/${agent.id}`, 'PATCH', {name: name.trim()}), 'agents', 'discs');
  const remove = useApi(() => api(`/agents/${agent.id}`, 'DELETE'), 'agents', 'discs');
  const id = `reader-${agent.id}`;
  return (
    <fieldset className="panel" aria-labelledby={id}>
      <legend id={id}>{text.agent(agent)}</legend>
      {confirm.dialog}
      <div>
        <span className="chip">{agent.outdated ? td('outdated') : agent.online ? t('online') : td('offline')}</span>
      </div>
      {agent.outdated && (
        <p>
          <OutdatedHelp agent={agent} />
        </p>
      )}
      {agent.drives.length > 0 && <small>{agent.drives.map((d) => d.model).join(', ')}</small>}
      {!agent.online && agent.last_seen && <small>{t('lastSeen', {when: text.when(agent.last_seen)})}</small>}
      {agent.builtin ? (
        <p>{t('serverHelp')}</p>
      ) : (
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            if (name.trim()) save.mutate(undefined);
          }}
        >
          <label>
            {t('name')}
            <input
              required
              maxLength={80}
              value={name}
              onChange={(e) => {
                save.reset();
                setName(e.target.value);
              }}
            />
          </label>
          <button type="submit" className="btn primary" disabled={save.isPending}>
            {t('save')}
          </button>
          <button
            type="button"
            className="btn danger"
            disabled={remove.isPending}
            onClick={() => confirm.ask(t('confirmRemove', {name: agent.name}), () => remove.mutate(undefined))}
          >
            {t('remove')}
          </button>
          {save.isSuccess && <span role="status">{t('saved')}</span>}
        </form>
      )}
      <Err error={save.error ?? remove.error} />
    </fieldset>
  );
}

/** Settings > Disc readers: the paired computers and "Add a computer". */
export function DiscReaders() {
  const t = useTranslations('discReaders');
  const te = useTranslations();
  // polled: a computer shows up here seconds after its pairing command
  const agents = useQuery({queryKey: ['agents'], queryFn: () => api<{items: Agent[]}>('/agents'), refetchInterval: 5000});
  const list = agents.data?.items.filter(shown);
  return (
    <section aria-labelledby="readers-h">
      <h2 id="readers-h">{t('paired')}</h2>
      {agents.isPending && <p aria-busy="true">{te('app.loading')}</p>}
      {list?.length === 0 && <p>{t('none')}</p>}
      {list?.map((a) => (
        <ReaderCard key={a.id} agent={a} />
      ))}
      <Err error={agents.error} />
      <div className="row">
        <AddComputer />
        <div className="label-row">
          <a className="btn" href={RELEASES} target="_blank" rel="noopener noreferrer" aria-describedby="download-help">
            {t('download')}
          </a>
          <Help id="download-help" text={t('downloadHelp')} />
        </div>
      </div>
    </section>
  );
}
