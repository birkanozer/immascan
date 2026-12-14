'use client';
import {useQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useEffect, useState} from 'react';
import {api} from '@/lib/api';
import {type AdvancedKey, autoValue, clampStep, type ColourAuto, type Draft, keepsTone, liveDraft, NO_ADVANCED, RANGES} from '@/lib/colour';
import type {Colour} from './restore-panel';

const ROWS: {key: AdvancedKey; label: string; unit?: string}[] = [
  {key: 'black_pct', label: 'blackPoint', unit: '%'},
  {key: 'white_pct', label: 'whitePoint', unit: '%'},
  {key: 'balance', label: 'balance', unit: '%'},
  {key: 'gamma_r', label: 'gammaR'},
  {key: 'gamma_g', label: 'gammaG'},
  {key: 'gamma_b', label: 'gammaB'},
  {key: 'l_black', label: 'lBlack'},
  {key: 'l_white', label: 'lWhite'},
  {key: 'lift', label: 'lift'},
  {key: 'clahe_clip', label: 'claheClip'},
];

/** Every step of the colour pipeline, collapsed by default. A slider shows the stored override,
 * else the value worked out automatically for this photo; moving it stores an override (saved
 * after a pause, one render per drag), "Auto" or "Reset to automatic" take it back. */
export function ColourAdvanced({
  photoId,
  colour,
  gen,
  onChange,
  onLive,
}: {
  photoId: string;
  colour: Colour;
  gen: number; // preset/tone switches so far (see liveDraft)
  onChange: (c: Colour) => void;
  onLive?: (c: Colour) => void;
}) {
  const t = useTranslations('restore.advanced');
  const [open, setOpen] = useState(false);
  const [draftState, setDraftState] = useState<Draft>({gen, values: {}}); // mount with key={photo.id}
  const draft = liveDraft(draftState, gen);
  const setDraft = (values: Draft['values']) => setDraftState({gen, values});
  const keep = keepsTone(colour);
  const auto = useQuery({
    queryKey: ['colour-auto', photoId, colour.preset, keep],
    queryFn: () => api<ColourAuto>(`/photos/${photoId}/colour/auto?preset=${colour.preset}&keep_tone=${keep}`),
    enabled: open,
    staleTime: Infinity, // the automatic values depend on the master and the preset only
  });
  const adv = colour.advanced;
  useEffect(() => {
    if (!Object.keys(draft).length) return;
    const timer = setTimeout(() => {
      onChange({...colour, advanced: {...adv, ...draft}});
      setDraftState((d) => ({...d, values: {}})); // once: a failed save is not retried, the sliders show the stored values
    }, 400);
    return () => clearTimeout(timer);
  }, [draft, colour, adv, onChange]); // a switch changes `draft` to {}: the timer is cleared

  const set = (key: AdvancedKey, v: number | null) => {
    const next = {...draft, [key]: v};
    setDraft(next);
    onLive?.({...colour, advanced: {...adv, ...next}});
  };
  const touched = ROWS.some(({key}) => (key in draft ? draft[key] : adv[key]) !== null);
  return (
    <details className="advanced" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>{t('title')}</summary>
      {auto.isPending ? (
        <p aria-busy="true">{t('loading')}</p>
      ) : auto.isError || !auto.data ? (
        <p role="alert">{t('failed')}</p>
      ) : (
        <>
          <p>
            <small>{t('help')}</small>
          </p>
          {!auto.data.paper && !keep && ( // with the tone kept there is no balance step to miss
            <p>
              <small>{t('noPaper')}</small>
            </p>
          )}
          {ROWS.map(({key, label, unit}) => {
            const stored = key in draft ? draft[key] : adv[key];
            const automatic = autoValue(auto.data, key);
            const shown = clampStep(key, stored ?? automatic);
            const unused = key === 'balance' && keep; // keeping the tone skips the neutral balance
            const off = !colour.enabled || (key === 'clahe_clip' && !colour.clahe) || unused;
            return (
              <div key={key} className="adv-row">
                <label>
                  <span>
                    {t(label)}: <output>{shown}</output>
                    {unit ? ` ${unit}` : ''}
                  </span>
                  <input
                    type="range"
                    {...RANGES[key]}
                    value={shown}
                    disabled={off}
                    aria-describedby={`${key}-auto`}
                    onChange={(e) => set(key, Number(e.target.value))}
                  />
                </label>
                <small id={`${key}-auto`}>
                  {unused ? t('balanceKept') : stored === null ? t('automatic') : t('automaticWas', {value: Number(automatic.toFixed(2))})}
                </small>
                {stored !== null && (
                  <button type="button" className="btn" disabled={off} onClick={() => set(key, null)}>
                    {t('auto')}
                  </button>
                )}
              </div>
            );
          })}
          <button
            type="button"
            className="btn"
            disabled={!colour.enabled || !touched}
            onClick={() => {
              setDraft({});
              onChange({...colour, advanced: NO_ADVANCED});
            }}
          >
            {t('reset')}
          </button>
        </>
      )}
    </details>
  );
}
