'use client';
import {useTranslations} from 'next-intl';
import {useState} from 'react';
import {Link} from '@/i18n/navigation';
import {type Album, DEFAULT_ALBUM} from '@/lib/albums';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {useApi} from '@/lib/geo';

/** The album name as shown: the built-in one is named in the UI language. */
export function useAlbumName() {
  const t = useTranslations('albums');
  return (a: Album | undefined) => (!a || a.builtin ? t('default') : (a.name ?? ''));
}

/** Pick the album the next scans and imports go to, or make a new one (it is picked). */
export function AlbumPicker({albums, value, onChange}: {albums: Album[]; value: string; onChange: (id: string) => void}) {
  const t = useTranslations('albums');
  const te = useTranslations();
  const name = useAlbumName();
  const [draft, setDraft] = useState('');
  const create = useApi((n: string) => api<Album>('/albums', 'POST', {name: n}), 'albums');
  return (
    <section aria-labelledby="album-title">
      <h2 id="album-title">{t('album')}</h2>
      <div className="row">
        <label>
          {t('scanInto')}
          <select value={value} onChange={(e) => onChange(e.target.value)}>
            {albums.map((a) => (
              <option key={a.id} value={a.id}>
                {name(a)}
              </option>
            ))}
          </select>
        </label>
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault();
            create.mutate(draft, {
              onSuccess: (a) => {
                setDraft('');
                onChange(a.id);
              },
            });
          }}
        >
          <label>
            {t('newName')}
            <input value={draft} required maxLength={80} onChange={(e) => setDraft(e.target.value)} />
          </label>
          <button type="submit" className="btn" disabled={create.isPending}>
            {t('create')}
          </button>
        </form>
        <Link href="/albums">{t('manage')}</Link>
      </div>
      <p>
        <small>{t(value === DEFAULT_ALBUM ? 'defaultHelp' : 'presetsHelp')}</small>
      </p>
      {create.isError && <p role="alert">{te(errorKey(errorCode(create.error)))}</p>}
    </section>
  );
}
