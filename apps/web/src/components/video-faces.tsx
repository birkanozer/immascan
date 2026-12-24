'use client';
import {keepPreviousData, useQuery, useQueryClient} from '@tanstack/react-query';
import {useFormatter, useLocale, useTranslations} from 'next-intl';
import {useState} from 'react';
import {Err} from '@/components/err';
import {api} from '@/lib/api';
import {errorCode} from '@/lib/errors';
import type {Face, FaceAct, Person} from '@/lib/faces';
import {clock, faceSearch, spoken, type Video} from '@/lib/video';
import {FaceNaming, useFaceNames} from './face-naming';

/** The Faces tab of a video: one card per person, longest on screen first; the open one is named like a face in a
 * photo. Key it by the photo. `onLook`: it is to be looked through (again). */
export function VideoFaces({photoId, video, onLook}: {photoId: string; video: Video; onLook: () => Promise<void>}) {
  const t = useTranslations('faces');
  const format = useFormatter();
  const locale = useLocale();
  const qc = useQueryClient();
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const faces = useQuery({
    queryKey: ['faces', photoId, video.scan], // they are there when the search ends
    queryFn: () => api<Face[]>(`/photos/${photoId}/faces`),
    placeholderData: keepPreviousData,
  });
  const people = useQuery({queryKey: ['people'], queryFn: () => api<Person[]>('/people')});
  const {label} = useFaceNames(people.data);
  const act: FaceAct = async (work) => {
    setError(null);
    try {
      return await work();
    } catch (err) {
      setError(errorCode(err));
    } finally {
      await Promise.all([qc.invalidateQueries({queryKey: ['faces', photoId]}), qc.invalidateQueries({queryKey: ['people']})]);
    }
  };
  const look = () =>
    act(async () => {
      await api(`/photos/${photoId}/video/scan`, 'POST', {faces: true});
      await onLook();
    });
  const state = faceSearch(video);
  const list = faces.data ?? [];

  return (
    <div className="face-panel panel">
      <h2>{t('title')}</h2>
      {state === 'off' && <p>{t('video.off')}</p>}
      {state === 'failed' && <p>{t('video.failed')}</p>}
      {state === 'looking' &&
        (video.scan === 'waiting' ? (
          <p>{t('video.waiting')}</p>
        ) : (
          <label>
            {t('video.looking', {percent: format.number(video.progress, {style: 'percent'})})}
            <progress value={video.progress} max={1} />
          </label>
        ))}
      <div className="toolbar">
        <button type="button" className="btn" onClick={look}>
          {t(state === 'off' ? 'video.lookHere' : 'video.again')}
        </button>
      </div>
      <Err error={(error === 'video_busy' && state !== 'looking' ? null : error) ?? faces.error} />
      {state === 'done' && faces.isSuccess && list.length === 0 && <p>{t('none')}</p>}
      {list.length > 0 && (
        <ul className="video-faces">
          {list.map((f, i) => (
            <li key={f.id} className="panel">
              <button type="button" className="btn" aria-expanded={open === f.id} onClick={() => setOpen(open === f.id ? null : f.id)}>
                {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
                <img src={`/api/samples/${f.sample_id}/crop`} alt="" />
                <span>
                  {label(f, i)}
                  {f.confirmed && f.person_id ? ' ✓' : ''}
                  {f.at_ms !== null && f.seconds !== null && (
                    <small>{t('video.onScreen', {time: spoken(f.seconds * 1000, locale), at: clock(f.at_ms, true)})}</small>
                  )}
                </span>
              </button>
              {open === f.id && <FaceNaming face={f} people={people.data ?? []} act={act} onDelete={() => void act(() => api(`/faces/${f.id}`, 'DELETE'))} />}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
