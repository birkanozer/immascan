'use client';
import {useTranslations} from 'next-intl';
import {useConfirm} from '@/components/confirm';
import {DiscChip, useReader} from '@/components/disc-card';
import {useDiscAction} from '@/components/disc-drive';
import {DiscFiles} from '@/components/disc-files';
import {DiscPhotosSection} from '@/components/disc-photos';
import {useDiscText} from '@/components/disc-text';
import {Err} from '@/components/err';
import {useRouter} from '@/i18n/navigation';
import {api} from '@/lib/api';
import {type Agent, type Disc, discStatus, driveAction, filmsOffer, goodShare, holder, photosState, readShare, stripLabel, unread, useDiscPhotos} from '@/lib/discs';
import {useApi} from '@/lib/geo';

/** The whole disc as one bar, 200 cells from its first to its last sector. */
function SectorMap({disc}: {disc: Disc}) {
  const t = useTranslations('discs');
  const text = useDiscText();
  const {read, areas} = stripLabel(disc);
  return (
    <>
      <h3>{t('map')}</h3>
      <div className="map-strip" role="img" aria-label={t('mapLabel', {read: text.share(read), areas})}>
        {disc.strip.map((s, i) => (
          <i key={i} className={s === 'skipped' ? 'unread' : s} />
        ))}
      </div>
      <p className="legend">
        {(['good', 'bad', 'unread'] as const).map((s) => (
          <span key={s}>
            <i className={s} aria-hidden="true" />
            {t(`legend.${s}`)}
          </span>
        ))}
      </p>
    </>
  );
}

/** One disc: how its reading went or goes, its files, its image. */
export function DiscView({disc, agents}: {disc: Disc; agents: Agent[]}) {
  const t = useTranslations('discs');
  const text = useDiscText();
  const router = useRouter();
  const confirm = useConfirm();
  const act = useDiscAction(disc);
  const reader = useReader(disc, agents);
  const remove = useApi(async () => {
    await api(`/discs/${disc.id}`, 'DELETE');
    router.replace('/discs'); // before the list refetches: this page would say "no longer here"
  }, 'discs');
  const photos = useDiscPhotos(disc).data;
  const inPhotos = photos && photosState(photos);
  const question = [
    t('confirmDelete', {name: text.name(disc)}),
    disc.films === 'missing' && t('films.confirm'),
    photos && photos.new + photos.videos.new > 0 && t('photos.confirmNew', text.things(photos.new, photos.videos.new)),
    photos && photos.others > 0 && t('photos.others', {count: photos.others, discs: 1}),
    inPhotos && inPhotos.failed + inPhotos.failedVideos > 0 && t('photos.confirmFailed', text.things(inPhotos.failed, inPhotos.failedVideos)),
  ];
  const status = discStatus(disc);
  const active = disc.state === 'reading' || disc.state === 'waiting';
  const here = holder(agents, disc.id);
  const next = here ? driveAction(here.drive, disc) : 'none';
  const films = filmsOffer(disc, here);
  const unfinished = !active && disc.good_bytes < disc.bytes;
  const left = text.left(disc);
  // the list is made when a read ends: nothing to show during the first one
  const listed = disc.state !== 'new' && (!active || disc.indexing || disc.counts.photo + disc.counts.video + disc.counts.other > 0);
  return (
    <>
      {confirm.dialog}
      <h1>{text.name(disc)}</h1>
      <section aria-labelledby="reading-h">
        <h2 id="reading-h">
          <span aria-live="polite">{t(`heading.${status}`)}</span>
        </h2>
        <div className="head">
          <p>{[disc.media.toUpperCase(), text.size(disc.bytes), reader ?? (here && text.drive(here.agent, here.drive))].filter(Boolean).join(' · ')}</p>
          <DiscChip disc={disc} />
        </div>
        {!active && <Err error={disc.last_error} />}
        {here && next === 'move' && <p>{t('elsewhere', {drive: text.drive(here.agent, here.drive)})}</p>}
        {disc.progress && (
          <>
            {disc.progress.pass && (
              <p>
                <strong>{t('pass', {pass: disc.progress.pass})}:</strong> {t(`passHelp.${disc.progress.pass}`)}
              </p>
            )}
            <progress value={readShare(disc)} max={1} aria-label={t('heading.reading')} />
            <dl>
              {disc.progress.bytes_per_s !== null && (
                <>
                  <dt>{t('speed')}</dt>
                  <dd>{text.speed(disc.progress.bytes_per_s)}</dd>
                </>
              )}
              {left && (
                <>
                  <dt>{t('remaining')}</dt>
                  <dd>{t('aboutTime', {time: left})}</dd>
                </>
              )}
              <dt>{t('good')}</dt>
              <dd>{text.share(goodShare(disc))}</dd>
            </dl>
          </>
        )}
        {!disc.progress && disc.state !== 'new' && (
          <p>
            <strong>{t('share', {share: text.share(goodShare(disc))})}</strong>
            {disc.bad_bytes > 0 && ` · ${t('unreadable', {size: text.size(disc.bad_bytes)})}`}
          </p>
        )}
        {disc.state !== 'new' && <SectorMap disc={disc} />}
        {disc.skipped_tracks > 0 && <p>{t('skippedTracks', {count: disc.skipped_tracks})}</p>}
        {films && (
          <p>
            {disc.films === 'missing' && t('films.missing')}{' '}
            {films === 'insert' && t('films.insert')}
            {films === 'update' && here && t('films.update', {builtin: String(here.agent.builtin), name: here.agent.name})}
          </p>
        )}
        <div className="row">
          {/* "Continue reading" takes them too */}
          {here && films === 'read' && next !== 'resume' && (
            <button type="button" className="btn primary" disabled={act.isPending} onClick={() => act.mutate({action: 'read', ...here})}>
              {t('films.read')}
            </button>
          )}
          {here && next !== 'none' && next !== 'stop' && (
            <button
              type="button"
              className={next === 'retry' ? 'btn' : 'btn primary'}
              disabled={act.isPending}
              onClick={() => act.mutate({action: next, ...here})}
            >
              {t(`action.${next}`)}
            </button>
          )}
          {active && (
            <button type="button" className="btn" disabled={act.isPending} onClick={() => act.mutate({action: 'stop'})}>
              {t('action.stop')}
            </button>
          )}
        </div>
        <Err error={act.error} />
        {active && next !== 'move' && <p className="hint">{t(disc.state === 'waiting' ? 'waitingHelp' : 'leaveHelp')}</p>}
        {/* `no_medium` above already says to insert it again */}
        {unfinished && (here || disc.last_error !== 'no_medium') && (
          <p className="hint">{t(here ? (next === 'retry' ? 'retryHelp' : 'stoppedHelp') : unread(disc) ? 'insertHelp' : 'insertRetryHelp')}</p>
        )}
      </section>
      {listed && disc.counts.photo + disc.counts.video > 0 && <DiscPhotosSection disc={disc} />}
      {listed && <DiscFiles disc={disc} />}
      {disc.state !== 'new' && (
        <section aria-labelledby="image-h">
          <h2 id="image-h">{t('image')}</h2>
          <p>{t.rich('imageSize', {size: text.size(disc.image_bytes), b: (chunks) => <strong>{chunks}</strong>})}</p>
          <div className="row">
            {disc.good_bytes > 0 && (
              <a className="btn" href={`/api/discs/${disc.id}/image`} download>
                {t('downloadImage')}
              </a>
            )}
            <button
              type="button"
              className="btn danger"
              disabled={active || inPhotos?.importing || remove.isPending}
              onClick={() => confirm.ask(question.filter(Boolean).join(' '), () => remove.mutate(undefined))}
            >
              {t('delete')}
            </button>
          </div>
          <Err error={remove.error} />
          <p className="hint">{t('deleteHelp')}</p>
        </section>
      )}
    </>
  );
}
