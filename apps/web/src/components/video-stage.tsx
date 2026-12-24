'use client';
import {useLocale, useTranslations} from 'next-intl';
import {useState} from 'react';
import {clock, looking, spoken, type Video, videoKind, videoNotes} from '@/lib/video';

type Props = {id: string; video: Video; poster: string; label: string};

/** The length on a video's picture. For the eye only: name the button or picture with `withLength`. */
export function VideoBadge({video}: {video: Video}) {
  // drawn by the style sheet: as text in a button it would have to be part of the button's name
  return <span className="video-badge" aria-hidden="true" data-length={video.duration_ms === null ? '' : clock(video.duration_ms)} />;
}

/** The player, or the poster and a download when a browser cannot play the video. Key it by the photo. */
export function VideoPlayer({id, video, poster, label, className}: Props & {className: string}) {
  const t = useTranslations('review.video');
  const [failed, setFailed] = useState(false);
  const plays = video.playable && !failed;
  const size = {width: video.width, height: video.height, style: {'--ar': video.width / video.height} as React.CSSProperties};
  return (
    <>
      <div className={className}>
        {plays ? (
          <video
            {...size}
            src={`/api/photos/${id}/video`}
            poster={poster}
            aria-label={label}
            controls
            playsInline
            preload="metadata"
            onError={() => setFailed(true)}
            // a picture the browser cannot decode (10 bits) plays as sound only
            onLoadedMetadata={(e) => e.currentTarget.videoWidth === 0 && setFailed(true)}
          />
        ) : (
          // eslint-disable-next-line @next/next/no-img-element -- static export, API-served image
          <img {...size} src={poster} alt={label} />
        )}
      </div>
      {!plays && (
        <p className="hint">
          {t('cannotPlay')}{' '}
          <a href={`/api/photos/${id}/video?download=true`} download>
            {t('download')}
          </a>
        </p>
      )}
    </>
  );
}

/** A video in place of the photo in Review, over ten pictures from it. */
export function VideoStage(props: Props) {
  const {id, video} = props;
  const t = useTranslations('review.video');
  return (
    <div className="compare-wrap video-stage">
      <VideoPlayer {...props} className="compare-frame video-frame" />
      {video.strip ? (
        <div className="video-strip" role="group" aria-label={t('strip')} tabIndex={0}>
          {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
          <img src={`/api/photos/${id}/strip`} alt="" />
        </div>
      ) : (
        looking(video) && <p className="hint">{t('stripSoon')}</p>
      )}
    </div>
  );
}

/** What it is and what to know about it, over the fields in Details. */
export function VideoFacts({video, name, damaged}: {video: Video; name: string; damaged: boolean}) {
  const t = useTranslations('review.video');
  const locale = useLocale();
  const kind = videoKind(video, name);
  return (
    <div>
      <p className="hint">
        {[
          kind === 'dvd' || kind === 'vcd' ? t(kind) : kind,
          `${video.width}x${video.height}`,
          video.duration_ms !== null && spoken(video.duration_ms, locale),
        ]
          .filter(Boolean)
          .join(' · ')}
      </p>
      {videoNotes(video, damaged).map((note) => (
        <p key={note} className="hint">
          {t(`notes.${note}`)}
        </p>
      ))}
    </div>
  );
}
