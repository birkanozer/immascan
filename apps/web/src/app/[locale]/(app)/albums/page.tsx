'use client';
import {useQuery} from '@tanstack/react-query';
import {useLocale, useTranslations} from 'next-intl';
import {useId, useState} from 'react';
import {useAlbumName} from '@/components/album-picker';
import {Err} from '@/components/err';
import {FormatSelect} from '@/components/format-select';
import {ColourSelect, DefaultPresetSelect, KeepToneSelect} from '@/components/colour-select';
import {Help} from '@/components/help';
import {PlaceField} from '@/components/place-field';
import {Link} from '@/i18n/navigation';
import {type Album, type AlbumPresets, useAlbums} from '@/lib/albums';
import {useConfirm} from '@/components/confirm';
import {api} from '@/lib/api';
import {parseDate, previewDate} from '@/lib/dates';
import {useApi} from '@/lib/geo';
import type {PhotoPlace} from '@/lib/meta';
import {colourChoice, colourValue, type Scanner} from '@/lib/scan';

const MODES = ['color', 'gray', 'lineart'];

/** Follow (null), on or off, for a yes/no preset. */
function TriSelect({label, value, onChange}: {label: string; value: boolean | null; onChange: (v: boolean | null) => void}) {
  const t = useTranslations('albums');
  return (
    <label>
      {label}
      <select value={colourChoice(value)} onChange={(e) => onChange(colourValue(e.target.value as '' | 'true' | 'false'))}>
        <option value="">{t('follow')}</option>
        <option value="true">{t('on')}</option>
        <option value="false">{t('off')}</option>
      </select>
    </label>
  );
}

/** Off unless the album turns it on: a disc photo is a finished file, sent as it is. */
function DiscColour({value, onChange}: {value: boolean | null; onChange: (v: boolean) => void}) {
  const t = useTranslations('albums');
  const id = useId();
  const help = `${id}-help`;
  return (
    <div className="field">
      <div className="label-row">
        <label htmlFor={id}>{t('discColour')}</label>
        <Help id={help} text={t('discColourHelp')} />
      </div>
      <select id={id} value={String(value ?? false)} aria-describedby={help} onChange={(e) => onChange(e.target.value === 'true')}>
        <option value="false">{t('offDefault')}</option>
        <option value="true">{t('on')}</option>
      </select>
    </div>
  );
}

/** One album: name, the Scan page presets, and the bulk date and place for its photos' empty fields. */
function AlbumCard({album, scanners}: {album: Album; scanners: Scanner[]}) {
  const t = useTranslations();
  const confirm = useConfirm();
  const locale = useLocale() as 'en' | 'tr';
  const dateHelp = useId();
  const [name, setName] = useState(album.name ?? '');
  const [presets, setPresets] = useState<AlbumPresets>(album.presets);
  const [dateText, setDateText] = useState<string | null>(null); // null = untouched
  const [place, setPlace] = useState<PhotoPlace | null | undefined>(undefined); // undefined = untouched
  const parsed = dateText === null ? null : dateText.trim() === '' ? {kind: 'none' as const, from: null, to: null, text: null} : parseDate(dateText);
  const invalid = dateText !== null && parsed === null;
  const save = useApi(
    () =>
      api(`/albums/${album.id}`, 'PATCH', {
        name,
        presets,
        ...(parsed ? {date: parsed} : {}),
        ...(place !== undefined ? {place} : {}),
      }),
    'albums',
    'photos',
  );
  const remove = useApi(() => api(`/albums/${album.id}`, 'DELETE'), 'albums', 'photos');
  const set = (change: Partial<AlbumPresets>) => {
    save.reset();
    setPresets((p) => ({...p, ...change}));
  };
  const id = `album-${album.id}`;
  return (
    <fieldset className="panel" aria-labelledby={`${id}-legend`}>
      <legend id={`${id}-legend`}>{album.name}</legend>
      {confirm.dialog}
      <small>{t('albums.count', {count: album.photos})}</small>
      <form
        className="album-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (!invalid) save.mutate(undefined);
        }}
      >
        <label>
          {t('albums.name')}
          <input required maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <h3>{t('albums.presets')}</h3>
        <div className="row">
          <label>
            {t('scan.scanner')}
            <select value={presets.scanner_id ?? ''} onChange={(e) => set({scanner_id: e.target.value || null})}>
              <option value="">{t('albums.follow')}</option>
              {scanners.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            {t('scan.resolution')}
            <input
              type="number"
              min={50}
              max={9600}
              value={presets.dpi ?? ''}
              placeholder={t('albums.follow')}
              onChange={(e) => set({dpi: e.target.value ? Number(e.target.value) : null})}
            />
          </label>
          <label>
            {t('scan.mode')}
            <select value={presets.mode ?? ''} onChange={(e) => set({mode: e.target.value || null})}>
              <option value="">{t('albums.follow')}</option>
              {MODES.map((m) => (
                <option key={m} value={m}>
                  {t(`scan.modes.${m}`)}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div className="row">
          <ColourSelect label={t('albums.autoColour')} value={colourChoice(presets.auto_colour)} onChange={(c) => set({auto_colour: colourValue(c)})} />
          <DefaultPresetSelect label={t('albums.colourPreset')} follow={t('albums.follow')} value={presets.colour_preset} onChange={(p) => set({colour_preset: p})} />
          <KeepToneSelect follow={t('albums.follow')} value={presets.keep_tone} onChange={(v) => set({keep_tone: v})} />
          <TriSelect label={t('albums.autoSplit')} value={presets.auto_split} onChange={(v) => set({auto_split: v})} />
          <DiscColour value={presets.disc_colour} onChange={(v) => set({disc_colour: v})} />
          <FormatSelect follow={t('albums.followJpeg')} value={presets.export_format} onChange={(f) => set({export_format: f})} />
        </div>
        <h3>{t('albums.bulk')}</h3>
        <p>
          <small>{t('albums.bulkHelp')}</small>
        </p>
        <label>
          {t('meta.date')}
          <input
            value={dateText ?? album.date.text ?? album.date.from ?? ''}
            placeholder={t('meta.datePlaceholder')}
            aria-invalid={invalid}
            aria-describedby={dateHelp}
            onChange={(e) => {
              save.reset();
              setDateText(e.target.value);
            }}
          />
        </label>
        <p id={dateHelp} className={invalid ? 'meta-field-error' : undefined} role={invalid ? 'alert' : undefined}>
          {invalid ? t('meta.dateInvalid') : parsed && parsed.kind !== 'none' ? previewDate(parsed, locale) : ''}
        </p>
        <PlaceField
          value={place === undefined ? album.place : place}
          onChange={(p) => {
            save.reset();
            setPlace(p);
          }}
        />
        <div className="row">
          <button type="submit" className="btn primary" disabled={save.isPending || invalid}>
            {t('albums.save')}
          </button>
          <Link href={{pathname: '/gallery', query: {album: album.id}}}>{t('albums.inGallery')}</Link>
          <button
            type="button"
            className="btn danger"
            disabled={remove.isPending}
            onClick={() =>
              confirm.ask(t('albums.confirmDelete', {name: album.name ?? ''}), () => remove.mutate(undefined))
            }
          >
            {t('albums.delete')}
          </button>
          {save.isSuccess && <span role="status">{t('albums.saved')}</span>}
        </div>
      </form>
      <Err error={save.error ?? remove.error} />
    </fieldset>
  );
}

export default function Page() {
  const t = useTranslations();
  const albums = useAlbums();
  const name = useAlbumName();
  const scanners = useQuery({queryKey: ['scanners'], queryFn: () => api<Scanner[]>('/scanners')});
  const [draft, setDraft] = useState('');
  const create = useApi((n: string) => api('/albums', 'POST', {name: n}), 'albums');
  const builtin = albums.data?.find((a) => a.builtin);
  return (
    <>
      <h1>{t('albums.title')}</h1>
      <p>{t('albums.intro')}</p>
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate(draft, {onSuccess: () => setDraft('')});
        }}
      >
        <label>
          {t('albums.newName')}
          <input value={draft} required maxLength={80} onChange={(e) => setDraft(e.target.value)} />
        </label>
        <button type="submit" className="btn primary" disabled={create.isPending}>
          {t('albums.create')}
        </button>
      </form>
      <Err error={create.error ?? albums.error ?? scanners.error} />
      {albums.isPending && <p aria-busy="true">{t('app.loading')}</p>}
      {builtin && (
        <fieldset className="panel" aria-labelledby="album-default-legend">
          <legend id="album-default-legend">{name(builtin)}</legend>
          <small>{t('albums.count', {count: builtin.photos})}</small>
          <p>{t('albums.defaultHelp')}</p>
          <Link href={{pathname: '/gallery', query: {album: builtin.id}}}>{t('albums.inGallery')}</Link>
        </fieldset>
      )}
      {albums.data
        ?.filter((a) => !a.builtin)
        .map((a) => (
          <AlbumCard key={a.id} album={a} scanners={scanners.data ?? []} />
        ))}
    </>
  );
}
