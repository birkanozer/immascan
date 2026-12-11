'use client';
import {useQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {ConfirmDialog, confirmDialog} from 'primereact/confirmdialog';
import {useState} from 'react';
import {AddScanner} from '@/components/add-scanner';
import {ColourSelect} from '@/components/colour-select';
import {SettingsNav} from '@/components/settings-nav';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {useApi} from '@/lib/geo';
import {colourChoice, colourValue, type Detected, type Options, type Presets, type Scanner} from '@/lib/scan';

const MODES = ['color', 'gray', 'lineart'];

function Err({error}: {error: unknown}) {
  const t = useTranslations();
  return error ? <p role="alert">{t(errorKey(errorCode(error)))}</p> : null;
}

/** One added scanner: its name and the Scan page's defaults. Choices come from the device when
 * it answers; when it is off, any dpi can be typed (a scan checks it against the device). */
function ScannerCard({scanner}: {scanner: Scanner}) {
  const t = useTranslations();
  const options = useQuery({
    queryKey: ['options', scanner.id],
    queryFn: () => api<Options>(`/scanners/${scanner.id}/options`),
    retry: false,
  });
  const [name, setName] = useState(scanner.name);
  const [presets, setPresets] = useState<Presets>(scanner.presets);
  const save = useApi(() => api(`/scanners/${scanner.id}`, 'PATCH', {name, presets}), 'scanners');
  const remove = useApi(() => api(`/scanners/${scanner.id}`, 'DELETE'), 'scanners');
  const opts = options.data;
  const set = (change: Partial<Presets>) => {
    save.reset();
    setPresets((p) => ({...p, ...change}));
  };
  const id = `scanner-${scanner.id}`;

  return (
    <fieldset className="panel" aria-labelledby={`${id}-legend`}>
      <legend id={`${id}-legend`}>{scanner.name}</legend>
      <small>
        {scanner.model} · <code>{scanner.device}</code>
      </small>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate(undefined);
        }}
      >
        <div className="row">
          <label>
            {t('scanners.name')}
            <input required maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <label>
            {t('scan.resolution')}
            {opts ? (
              <select value={presets.dpi ?? ''} onChange={(e) => set({dpi: e.target.value ? Number(e.target.value) : null})}>
                <option value="">{t('scanners.default')}</option>
                {opts.resolutions.map((d) => (
                  <option key={d} value={d}>
                    {t('scan.dpi', {dpi: d})}
                  </option>
                ))}
              </select>
            ) : (
              <input
                type="number"
                min={50}
                max={9600}
                value={presets.dpi ?? ''}
                placeholder={t('scanners.default')}
                onChange={(e) => set({dpi: e.target.value ? Number(e.target.value) : null})}
              />
            )}
          </label>
          <label>
            {t('scan.mode')}
            <select value={presets.mode ?? ''} onChange={(e) => set({mode: e.target.value || null})}>
              <option value="">{t('scanners.default')}</option>
              {(opts?.modes ?? MODES).map((m) => (
                <option key={m} value={m}>
                  {t(`scan.modes.${m}`)}
                </option>
              ))}
            </select>
          </label>
        </div>
        <ColourSelect value={colourChoice(presets.auto_colour)} onChange={(c) => set({auto_colour: colourValue(c)})} />
        {options.isError && (errorCode(options.error) === 'scanner_device_missing' ? <MovedDevice scanner={scanner} /> : <p>{t('scanners.offline')}</p>)}
        <div className="row">
          <button type="submit" className="btn primary" disabled={save.isPending}>
            {t('scanners.save')}
          </button>
          <button
            type="button"
            className="btn"
            disabled={remove.isPending}
            onClick={() =>
              confirmDialog({
                group: 'scanners',
                message: t('scanners.confirmRemove', {name: scanner.name}),
                acceptLabel: t('app.confirm'),
                rejectLabel: t('app.cancel'),
                acceptClassName: 'p-button-danger',
                accept: () => remove.mutate(undefined),
              })
            }
          >
            {t('scanners.remove')}
          </button>
          {save.isSuccess && <span role="status">{t('scanners.saved')}</span>}
        </div>
      </form>
      <Err error={save.error ?? remove.error} />
    </fieldset>
  );
}

/** A USB scanner no longer listed under its device name (plugged into another port): find it
 * again when the match is clear, or pick its device by hand. */
function MovedDevice({scanner}: {scanner: Scanner}) {
  const t = useTranslations();
  const found = useQuery({queryKey: ['scanners', 'detected'], queryFn: () => api<Detected[]>('/scanners/detected')});
  const [device, setDevice] = useState('');
  const rebind = useApi(() => api(`/scanners/${scanner.id}/rebind`, 'POST'), 'scanners', 'options');
  const pick = useApi(() => api(`/scanners/${scanner.id}`, 'PATCH', {sane_device: device}), 'scanners', 'options');
  return (
    <div role="group" aria-label={t('scanners.moved')}>
      <p>{t('errors.scanner_device_missing')}</p>
      <div className="row">
        <button type="button" className="btn" disabled={rebind.isPending} onClick={() => rebind.mutate(undefined)}>
          {t('scanners.findAgain')}
        </button>
        <label>
          {t('scanners.device')}
          <select value={device} onChange={(e) => setDevice(e.target.value)}>
            <option value="">{t('scanners.pickDevice')}</option>
            {found.data?.map((d) => (
              <option key={d.device} value={d.device}>
                {d.model} · {d.device}
              </option>
            ))}
          </select>
        </label>
        <button type="button" className="btn" disabled={!device || pick.isPending} onClick={() => pick.mutate(undefined)}>
          {t('scanners.useDevice')}
        </button>
      </div>
      <Err error={rebind.error ?? pick.error ?? found.error} />
    </div>
  );
}

/** USB and driver scanners SANE sees that are not added yet. */
function DetectedList() {
  const t = useTranslations('scanners');
  const found = useQuery({queryKey: ['scanners', 'detected'], queryFn: () => api<Detected[]>('/scanners/detected')});
  const add = useApi((device: string) => api('/scanners', 'POST', {sane_device: device}), 'scanners');
  return (
    <section aria-labelledby="detected-h">
      <h2 id="detected-h">{t('detected')}</h2>
      <p>{t('detectedHelp')}</p>
      {found.isPending && <p aria-busy="true">{t('searching')}</p>}
      {found.data?.length === 0 && <p>{t('noneDetected')}</p>}
      <ul>
        {found.data?.map((d) => (
          <li key={d.device} className="row">
            <span>
              {d.model} · <code>{d.device}</code>
            </span>
            <button type="button" className="btn" disabled={add.isPending} onClick={() => add.mutate(d.device)}>
              {t('add')}
            </button>
          </li>
        ))}
      </ul>
      <button type="button" className="btn" disabled={found.isFetching} onClick={() => found.refetch()}>
        {t('refresh')}
      </button>
      <Err error={found.error ?? add.error} />
    </section>
  );
}

export default function Page() {
  const t = useTranslations();
  const scanners = useQuery({queryKey: ['scanners'], queryFn: () => api<Scanner[]>('/scanners')});
  return (
    <>
      <SettingsNav />
      <ConfirmDialog group="scanners" />
      <h1>{t('scanners.title')}</h1>
      <p>{t('scanners.intro')}</p>
      <section aria-labelledby="added-h">
        <h2 id="added-h">{t('scanners.added')}</h2>
        {scanners.data?.length === 0 && <p>{t('scanners.none')}</p>}
        {scanners.data?.map((s) => (
          <ScannerCard key={s.id} scanner={s} />
        ))}
        <Err error={scanners.error} />
      </section>
      <DetectedList />
      <section aria-labelledby="escl-h">
        <h2 id="escl-h">{t('scanners.network')}</h2>
        <p>{t('scanners.networkHelp')}</p>
        <AddScanner />
      </section>
    </>
  );
}
