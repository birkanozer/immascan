'use client';
import {useTranslations} from 'next-intl';
import {AddComputer} from '@/components/add-computer';
import {DiscChip} from '@/components/disc-card';
import {useDiscText} from '@/components/disc-text';
import {Err} from '@/components/err';
import {Link, useRouter} from '@/i18n/navigation';
import {api} from '@/lib/api';
import {type Agent, type Disc, type Drive, discStatus, driveAction, goodShare, RELEASES, shown, unread} from '@/lib/discs';
import {errorKey} from '@/lib/errors';
import {useApi} from '@/lib/geo';

/** Start reading, continue (also in another drive), retry or stop the disc that is in `drive`. */
export function useDiscAction(disc: Disc | undefined) {
  return useApi(
    async ({action, agent, drive}: {action: 'read' | 'resume' | 'retry' | 'move' | 'stop'; agent?: Agent; drive?: Drive}) => {
      // a wanted read stays with its drive (409 disc_busy): to move it, stop it first
      if (action === 'stop' || action === 'move') await api(`/discs/${disc?.id}/stop`, 'POST');
      if (action === 'stop') return;
      const again = action === 'retry' || (action === 'move' && disc && !unread(disc));
      await api(`/discs/${disc?.id}/${again ? 'retry' : 'read'}`, 'POST', {drive: drive?.id, agent_id: agent?.id});
    },
    'discs',
  );
}

export function OutdatedHelp({agent}: {agent: Agent}) {
  return useTranslations('discs').rich(agent.builtin ? 'outdatedServerHelp' : 'outdatedHelp', {
    code: (chunks) => <code>{chunks}</code>,
    link: (chunks) => (
      <a href={RELEASES} target="_blank" rel="noopener noreferrer">
        {chunks}
      </a>
    ),
  });
}

function DrivePanel({agent, drive, disc}: {agent: Agent; drive: Drive; disc: Disc | undefined}) {
  const t = useTranslations('discs');
  const te = useTranslations();
  const text = useDiscText();
  const router = useRouter();
  const act = useDiscAction(disc);
  const action = driveAction(drive, disc);
  const read = disc !== undefined && disc.state !== 'new';
  const page = {pathname: '/discs', query: {id: disc?.id ?? ''}};
  return (
    <div className="panel">
      <div className="head">
        <h3>{text.drive(agent, drive)}</h3>
        <span className="chip">{t(`drive.${drive.state}`)}</span>
      </div>
      {disc && (
        <p>
          <strong>{text.name(disc)}</strong> · {text.size(disc.bytes)}
          {read && action !== 'stop' && (
            <>
              {' '}
              <span className="chip">{t('seen')}</span> {discStatus(disc) === 'films' && <DiscChip disc={disc} />}
            </>
          )}
        </p>
      )}
      {read && action !== 'stop' && disc.last_read_at && (
        <p className="hint">{t('readOn', {date: text.date(disc.last_read_at), share: text.share(goodShare(disc))})}</p>
      )}
      {drive.error && drive.error !== 'drive_error' ? (
        <p className="hint">{te(errorKey(drive.error))}</p>
      ) : (
        t.has(`driveHelp.${drive.state}`) && <p className="hint">{t(`driveHelp.${drive.state}`)}</p>
      )}
      {(read || action !== 'none') && (
        <div className="row">
          {action === 'stop' ? (
            <Link className="btn" href={page}>
              {t('action.progress')}
            </Link>
          ) : (
            read && (
              <Link className="btn primary" href={page}>
                {t('action.open')}
              </Link>
            )
          )}
          {action !== 'none' && action !== 'stop' && (
            <button
              type="button"
              className={read ? 'btn' : 'btn primary'}
              disabled={act.isPending}
              onClick={() => act.mutate({action, agent, drive}, {onSuccess: () => router.push(page)})}
            >
              {t(`action.${action}`)}
            </button>
          )}
        </div>
      )}
      <Err error={act.error} />
    </div>
  );
}

/** A computer without a drive to show: it is off, needs an update, or has no drive. */
function ComputerPanel({agent}: {agent: Agent}) {
  const t = useTranslations('discs');
  const text = useDiscText();
  return (
    <div className="panel off">
      <div className="head">
        <h3>{[text.agent(agent), agent.drives.map((d) => d.model).join(', ')].filter(Boolean).join(' – ')}</h3>
        <span className="chip">{t(agent.outdated ? 'outdated' : agent.online ? 'noDrive' : 'offline')}</span>
      </div>
      <p className="hint">
        {agent.outdated ? (
          <OutdatedHelp agent={agent} />
        ) : agent.online ? (
          t('noDriveHelp')
        ) : agent.last_seen ? (
          t('lastSeen', {when: text.when(agent.last_seen)})
        ) : (
          t('offlineHelp')
        )}
      </p>
    </div>
  );
}

/** Every drive of the server and the paired computers, with what can be done with the disc in it. */
export function DiscDrives({agents, discs}: {agents: Agent[]; discs: Disc[]}) {
  const t = useTranslations('discs');
  const list = agents.filter(shown);
  return (
    <section aria-labelledby="drives-h">
      <h2 id="drives-h">{t(list.length ? 'drives' : 'noComputer')}</h2>
      {!list.length && <p>{t('noComputerHelp')}</p>}
      {list.flatMap((a) =>
        a.online && !a.outdated && a.drives.length
          ? a.drives.map((d) => <DrivePanel key={`${a.id} ${d.id}`} agent={a} drive={d} disc={discs.find((x) => x.id === d.disc_id)} />)
          : [<ComputerPanel key={a.id} agent={a} />],
      )}
      {/* one place for both cases: its dialog stays open when the first computer appears */}
      <div className="row">
        <AddComputer primary={!list.length} />
      </div>
    </section>
  );
}
