'use client';
import {useLocale, useTranslations} from 'next-intl';
import {useId, useState} from 'react';
import {errorCode, errorKey} from '@/lib/errors';
import {parseDate, previewDate} from '@/lib/dates';
import {type MetaPatch, type PhotoMeta, type PhotoPlace, useSaveMeta} from '@/lib/meta';
import {PlaceField} from './place-field';

/**
 * Date, place and description of one photo, or of several at once (batch: every field starts
 * empty and only the fields the user touched are sent). The Review screen and the grid mount it.
 * Unsaved edits belong to the photo they were typed on: the form restarts when the ids change.
 */
export function MetadataPanel(props: {photos: PhotoMeta[]; onSaved?: (m: PhotoMeta[]) => void}) {
  return <Panel key={props.photos.map((p) => p.id).join()} {...props} />;
}

function Panel({photos, onSaved}: {photos: PhotoMeta[]; onSaved?: (m: PhotoMeta[]) => void}) {
  const t = useTranslations('meta');
  const te = useTranslations();
  const locale = useLocale() as 'en' | 'tr';
  const batch = photos.length > 1;
  const first = batch ? undefined : photos[0];
  const [dateText, setDateText] = useState<string | null>(null); // null = untouched
  const [place, setPlace] = useState<PhotoPlace | null | undefined>(undefined); // undefined = untouched
  const [description, setDescription] = useState<string | null>(null);
  const [dismissed, setDismissed] = useState(false);
  const previewId = useId();
  const save = useSaveMeta(photos.map((p) => p.id));

  const shownDate = dateText ?? first?.date.text ?? first?.date.from ?? '';
  const parsed = dateText === null ? null : parseDate(dateText);
  const invalid = dateText !== null && parsed === null;
  const dirty = (dateText !== null && !invalid) || place !== undefined || description !== null;

  const submit = () => {
    const patch: MetaPatch = {};
    if (parsed) patch.date = parsed;
    if (place !== undefined) patch.place = place;
    if (description !== null) patch.description = description;
    save.mutate(patch, {
      onSuccess: (m) => {
        setDateText(null);
        setPlace(undefined);
        setDescription(null);
        onSaved?.(m);
      },
    });
  };

  return (
    <form
      className="meta-panel"
      onSubmit={(e) => {
        e.preventDefault();
        if (dirty && !invalid) submit();
      }}
    >
      {batch && <p>{t('batch', {count: photos.length})}</p>}
      {!batch && first?.date_missing && !dismissed && (
        <p className="chip" role="status">
          {t('noDate')}{' '}
          <button type="button" className="btn" aria-label={t('dismiss')} onClick={() => setDismissed(true)}>
            ×
          </button>
        </p>
      )}
      <label>
        <span>
          {t('date')}
          {first?.date_from_album && dateText === null && <small> ({t('fromAlbum')})</small>}
        </span>
        <input
          value={shownDate}
          placeholder={t('datePlaceholder')}
          aria-invalid={invalid}
          aria-describedby={previewId}
          onChange={(e) => setDateText(e.target.value)}
        />
      </label>
      <p id={previewId} role={invalid ? 'alert' : undefined}>
        {invalid ? t('dateInvalid') : parsed ? previewDate(parsed, locale) : ''}
      </p>
      <PlaceField value={place === undefined ? (first?.place ?? null) : place} onChange={setPlace} />
      {first?.place_from_album && place === undefined && (
        <p>
          <small>{t('placeFromAlbum')}</small>
        </p>
      )}
      <label>
        {t('description')}
        <textarea value={description ?? first?.description ?? ''} onChange={(e) => setDescription(e.target.value)} />
      </label>
      {save.isError && <p role="alert">{te(errorKey(errorCode(save.error)))}</p>}
      <button type="submit" className="btn" disabled={!dirty || invalid || save.isPending}>
        {t('save')}
      </button>
    </form>
  );
}
