'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {ConfirmDialog, confirmDialog} from 'primereact/confirmdialog';
import {useState} from 'react';
import {AddScanner} from '@/components/add-scanner';
import {ColourSelect} from '@/components/colour-select';
import {MergeScanner} from '@/components/merge-scanner';
import {SettingsNav} from '@/components/settings-nav';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {useApi} from '@/lib/geo';
import {colourChoice, colourValue, type Detected, type Discovered, type Options, type Presets, type Scanner} from '@/lib/scan';
import {deviceLabels, mergeCandidates, movedPath, pathLabelKey} from '@/lib/scanner-paths';

const MODES = ['color', 'gray', 'lineart'];

function Err({error}: {error: unknown}) {
  const t = useTranslations();
  return error ? <p role="alert">{t(errorKey(errorCode(error)))}</p> : null;
}

/** One added scanner: its name and the Scan page's defaults. Choices come from the device when
 * it answers; when it is off, any dpi can be typed (a scan checks it against the device). */
function ScannerCard({scanner, all}: {scanner: Scanner; all: Scanner[]}) {
  const t = useTranslations();
  const qc = useQueryClient();
  const options = useQuery({
    queryKey: ['options', scanner.id],
    queryFn: () => api<Options>(`/scanners/${scanner.id}/options`),
    retry: false,
  });
  const [name, setName] = useState(scanner.name);
  const [presets, setPresets] = useState<Presets>(scanner.presets);
  // a merge that keeps the other scanner's name and defaults changes them under this card
  const sig = JSON.stringify([scanner.name, scanner.presets]);
  const [seen, setSeen] = useState(sig);
  if (seen !== sig) {
    setSeen(sig);
    setName(scanner.name);
    setPresets(scanner.presets);
  }
  const save = useApi(() => api(`/scanners/${scanner.id}`, 'PATCH', {name, presets}), 'scanners');
  const remove = useApi(() => api(`/scanners/${scanner.id}`, 'DELETE'), 'scanners');
  // waits for the scanner list only: the detected-devices list (scanimage -L) can take 10 s and would keep the buttons disabled
  const removePath = useMutation({
    mutationFn: (pid: string) => api(`/scanners/${scanner.id}/paths/${pid}`, 'DELETE'),
    onSuccess: async () => {
      void qc.invalidateQueries({queryKey: ['scanners', 'detected']});
      void qc.invalidateQueries({queryKey: ['scanners', 'discovered']});
      void qc.invalidateQueries({queryKey: ['options']});
      await qc.invalidateQueries({queryKey: ['scanners'], exact: true});
    },
  });
  const dropPath = (pid: string) => removePath.mutate(pid);
  const others = mergeCandidates(scanner, all);
  const opts = options.data;
  // a way that moved (replugged USB), even when another way still answers
  const moved = movedPath(opts, options.error);
  const set = (change: Partial<Presets>) => {
    save.reset();
    setPresets((p) => ({...p, ...change}));
  };
  const id = `scanner-${scanner.id}`;

  return (
    <fieldset className="panel" aria-labelledby={`${id}-legend`}>
      <legend id={`${id}-legend`}>{scanner.name}</legend>
      <small>{scanner.model}</small>
      <ul className="ways" aria-label={t('scanners.ways')}>
        {scanner.paths.map((p) => {
          const label = pathLabelKey(p.label);
          const text = label ? t(label) : p.label;
          return (
            <li key={p.id}>
              <span>
                {text} · <strong>{t(p.preferred ? 'scanners.preferred' : 'scanners.backup')}</strong>
              </span>
              <button
                type="button"
                className="btn btn-sm"
                disabled={removePath.isPending}
                aria-label={t('scanners.removePath', {path: text, name: scanner.name})}
                onClick={() =>
                  scanner.paths.length > 1
                    ? dropPath(p.id)
                    : confirmDialog({
                        group: 'scanners',
                        message: t('scanners.confirmRemove', {name: scanner.name}),
                        acceptLabel: t('app.confirm'),
                        rejectLabel: t('app.cancel'),
                        acceptClassName: 'p-button-danger',
                        accept: () => dropPath(p.id),
                      })
                }
              >
                {t('scanners.remove')}
              </button>
            </li>
          );
        })}
      </ul>
      {others.length > 0 && (
        <div>
          <MergeScanner scanner={scanner} others={others} />
        </div>
      )}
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
        {moved ? <MovedDevice scanner={scanner} pathId={moved} /> : options.isError && <p>{t('scanners.offline')}</p>}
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
            {t('scanners.removeScanner')}
          </button>
          {save.isSuccess && <span role="status">{t('scanners.saved')}</span>}
        </div>
      </form>
      <Err error={save.error ?? remove.error ?? removePath.error} />
    </fieldset>
  );
}

/** A USB way no longer listed under its device name (plugged into another port): find it
 * again when the match is clear, or pick its device by hand. */
function MovedDevice({scanner, pathId}: {scanner: Scanner; pathId: string}) {
  const t = useTranslations();
  const found = useQuery({queryKey: ['scanners', 'detected'], queryFn: () => api<Detected[]>('/scanners/detected')});
  const [device, setDevice] = useState('');
  const labels = deviceLabels(found.data ?? []);
  const url = `/scanners/${scanner.id}/paths/${pathId}/rebind`;
  const rebind = useApi(() => api(url, 'POST'), 'scanners', 'options');
  const pick = useApi(() => api(url, 'POST', {sane_device: device}), 'scanners', 'options');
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
            {found.data?.map((d, i) => (
              <option key={d.device} value={d.device}>
                {labels[i]}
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

/** eSCL scanners that answered mDNS (host network only), added like a typed address. */
function DiscoveredList() {
  const t = useTranslations('scanners');
  // each look is a 2 s network query: only on open and on "Look again", not on window focus
  const found = useQuery({
    queryKey: ['scanners', 'discovered'],
    queryFn: () => api<Discovered[]>('/scanners/discovered'),
    refetchOnWindowFocus: false,
    staleTime: Infinity,
  });
  return (
    <>
      <h3>{t('discovered')}</h3>
      {found.isPending && <p aria-busy="true">{t('searching')}</p>}
      {found.data?.length === 0 && <p>{t('noneDiscovered')}</p>}
      <ul>
        {found.data?.map((d) => (
          <li key={d.url} className="row">
            <span>
              {d.model} · <code>{d.url}</code>
            </span>
            <AddScanner found={d} onAdded={() => void found.refetch()} />
          </li>
        ))}
      </ul>
      <button type="button" className="btn" disabled={found.isFetching} onClick={() => found.refetch()}>
        {t('refresh')}
      </button>
      <Err error={found.error} />
    </>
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
          <ScannerCard key={s.id} scanner={s} all={scanners.data} />
        ))}
        <Err error={scanners.error} />
      </section>
      <DetectedList />
      <section aria-labelledby="escl-h">
        <h2 id="escl-h">{t('scanners.network')}</h2>
        <p>{t('scanners.networkHelp')}</p>
        <AddScanner />
        <DiscoveredList />
      </section>
    </>
  );
}
