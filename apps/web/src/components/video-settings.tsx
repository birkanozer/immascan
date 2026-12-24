'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useId} from 'react';
import {Err} from '@/components/err';
import {api} from '@/lib/api';
import {Help} from '@/components/help';

type VideoFaces = {enabled: boolean};

/** Settings > General: look for faces in new videos (off by itself on a computer with little memory). */
export function VideoSettings() {
  const t = useTranslations('videoFaces');
  const qc = useQueryClient();
  const helpId = useId();
  const saved = useQuery({queryKey: ['video-faces'], queryFn: () => api<VideoFaces>('/settings/video_faces')});
  const save = useMutation({
    mutationFn: (v: VideoFaces) => api<VideoFaces>('/settings/video_faces', 'PUT', v),
    onSuccess: (v) => qc.setQueryData(['video-faces'], v),
  });
  if (!saved.data) return <Err error={saved.error} />;
  return (
    <section>
      <h2>{t('title')}</h2>
      <p>{t('text')}</p>
      <div className="field">
        <div className="label-row">
          <label className="check">
            <input
              type="checkbox"
              checked={saved.data.enabled}
              disabled={save.isPending}
              aria-describedby={helpId}
              onChange={(e) => save.mutate({enabled: e.target.checked})}
            />
            {t('label')}
          </label>
          <Help id={helpId} text={t('help')} />
        </div>
      </div>
      <Err error={save.error} />
    </section>
  );
}
