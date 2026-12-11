'use client';
import {useMutation} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useState} from 'react';
import {ColourSelect} from '@/components/colour-select';
import {JobLine} from '@/components/job-line';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import type {Album} from '@/lib/albums';
import {type ColourChoice, colourChoice, colourValue, type ImportResult, importable} from '@/lib/scan';

/** Import files into `album`; colour correction starts from the album's preset. */
export function ImportPanel({album}: {album: Album}) {
  const t = useTranslations();
  const [pick, setColour] = useState<{album: string; colour: ColourChoice} | null>(null);
  const colour = pick?.album === album.id ? pick.colour : colourChoice(album.presets.auto_colour);
  const [over, setOver] = useState(false);
  const [skipped, setSkipped] = useState<string[]>([]);
  const [jobs, setJobs] = useState<{id: string; name: string}[]>([]);
  const [refused, setRefused] = useState<{name: string; error: string}[]>([]);
  const upload = useMutation({
    mutationFn: (files: File[]) => {
      const body = new FormData();
      files.forEach((f) => body.append('files', f));
      const choice = colourValue(colour);
      const query = new URLSearchParams({album_id: album.id, ...(choice === null ? {} : {auto_colour: String(choice)})});
      return api<ImportResult>(`/imports?${query}`, 'POST', body);
    },
    onSuccess: ({items}) => {
      setRefused(items.flatMap((i) => (i.error ? [{name: i.name ?? '', error: i.error}] : [])));
      setJobs((j) => [...items.flatMap((i) => (i.job ? [{id: i.job.id, name: i.name ?? ''}] : [])), ...j]);
    },
  });

  function take(list: FileList | null) {
    const files = Array.from(list ?? []);
    setSkipped(files.filter((f) => !importable(f.name)).map((f) => f.name));
    const ok = files.filter((f) => importable(f.name));
    if (ok.length) upload.mutate(ok);
  }

  return (
    <section aria-labelledby="import-title">
      <h2 id="import-title">{t('import.title')}</h2>
      <ColourSelect value={colour} onChange={(c) => setColour({album: album.id, colour: c})} />
      <div
        className={over ? 'dropzone over' : 'dropzone'}
        onDragOver={(e) => {
          e.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setOver(false);
          take(e.dataTransfer.files);
        }}
      >
        <p>{t('import.drop')}</p>
        <label>
          {t('import.choose')}
          <input
            type="file"
            multiple
            accept=".jpg,.jpeg,.png,.tif,.tiff,image/jpeg,image/png,image/tiff"
            disabled={upload.isPending}
            onChange={(e) => {
              take(e.target.files);
              e.target.value = '';
            }}
          />
        </label>
        {upload.isPending && <p aria-busy="true">{t('import.uploading')}</p>}
      </div>
      {skipped.length > 0 && <p role="alert">{t('import.skipped', {names: skipped.join(', ')})}</p>}
      {upload.isError && <p role="alert">{t(errorKey(errorCode(upload.error)))}</p>}
      {refused.map((r, i) => (
        <p key={i} role="alert">
          {r.name}: {t(errorKey(r.error))}
        </p>
      ))}
      <ul className="jobs">
        {jobs.map((j) => (
          <JobLine key={j.id} id={j.id} label={j.name} />
        ))}
      </ul>
    </section>
  );
}
