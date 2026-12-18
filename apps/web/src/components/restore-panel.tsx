'use client';
import {useQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useEffect, useId, useRef, useState} from 'react';
import {api} from '@/lib/api';
import {type Advanced, type Alike, type AutoPick, keepsTone, NO_ADVANCED, PRESETS, type Preset, pickInEffect, pickReason, pickSettings, sameAs, withPreset} from '@/lib/colour';
import {createHold} from '@/lib/hold';
import {ColourAdvanced} from './colour-advanced';
import {OverlayBadge} from './overlay-badge';

export type Colour = {enabled: boolean; strength: number; clahe: boolean; advanced: Advanced; preset: Preset; keep_tone: boolean | null; pick: AutoPick | null};

/** The presets as a strip of buttons, like a photo app's filters: a tap applies one, a press held
 * HOLD_MS shows it on the big photo (`onPeek`) until released, without applying. Keyboard and
 * screen readers apply with Enter or Space (the peek is a pointer shortcut; Compare covers the rest).
 * A preset that looks like an earlier one on this photo says so (`alike`). */
function PresetStrip({colour, alike, onApply, onPeek}: {colour: Colour; alike?: Alike; onApply: (p: Preset) => void; onPeek?: (c: Colour | null) => void}) {
  const t = useTranslations('restore');
  const hintId = useId();
  const peekRef = useRef(onPeek);
  const target = useRef<Colour | null>(null); // the look the press is on
  useEffect(() => {
    peekRef.current = onPeek;
  });
  const holdRef = useRef<ReturnType<typeof createHold> | null>(null);
  // made on first press (handlers only): its callbacks read the refs, never during render
  const hold = () =>
    (holdRef.current ??= createHold(
      () => target.current && peekRef.current?.(target.current),
      () => peekRef.current?.(null),
    ));
  const suppressClick = useRef(false);
  useEffect(() => () => holdRef.current?.cancel(), []); // a photo switch mid-peek ends the peek
  return (
    // while colour is off the buttons are disabled: the strip itself takes focus so it can still be scrolled by keyboard
    <div className="preset-strip" role="group" aria-label={t('preset')} aria-describedby={hintId} tabIndex={colour.enabled ? undefined : 0}>
      {PRESETS.map((p) => {
        const same = sameAs(p, alike);
        return (
          <button
            key={p}
            type="button"
            className="btn preset-btn"
            aria-pressed={colour.preset === p}
            aria-label={same ? t(`preset_${p}`) : undefined} // the name stays the preset's, the "same as" line describes it
            aria-describedby={same ? `${hintId}-${p}` : undefined}
            disabled={!colour.enabled}
            onPointerDown={(e) => {
              suppressClick.current = false;
              if ((e.pointerType === 'mouse' && e.button !== 0) || p === colour.preset) return; // nothing to peek at
              target.current = withPreset(colour, p);
              hold().down();
            }}
            onPointerUp={() => {
              if (hold().up() === 'hold') suppressClick.current = true;
            }}
            onPointerLeave={() => hold().cancel()}
            onPointerCancel={() => hold().cancel()}
            onBlur={() => hold().cancel()}
            onContextMenu={(e) => e.preventDefault()}
            onKeyDown={() => (suppressClick.current = false)} // a long press may end without a click: never swallow Enter/Space
            onClick={() => {
              if (suppressClick.current) {
                suppressClick.current = false;
                return;
              }
              if (p !== colour.preset) onApply(p);
            }}
          >
            {t(`preset_${p}`)}
            {same && (
              <small id={`${hintId}-${p}`} className="preset-same">
                {t('sameAs', {preset: t(`preset_${same}`)})}
              </small>
            )}
          </button>
        );
      })}
      <small id={hintId} className="sr-only">
        {t('presetHint')}
      </small>
    </div>
  );
}

/** Colour restoration controls for one photo. The strength slider saves after a pause, so a
 * drag queues one render, not one per step; `onLive` gets every unsaved value at once, for the
 * in-browser preview; `onPeek` shows a held preset without saving it. */
export function ColourControls({
  photoId,
  master,
  colour,
  onChange,
  onLive,
  onPeek,
}: {
  photoId: string;
  master: string; // changes when the photo is cut again (its presets are compared on the master)
  colour: Colour;
  onChange: (c: Colour) => void;
  onLive?: (c: Colour) => void;
  onPeek?: (c: Colour | null) => void;
}) {
  const t = useTranslations('restore');
  const [draft, setDraft] = useState<number | null>(null); // mount with key={photo.id}
  const [gen, setGen] = useState(0); // preset or tone switches: an unsaved Advanced draft is dropped
  const switchTo = (c: Colour) => {
    setGen((g) => g + 1);
    onChange(c);
  };
  const strength = draft ?? colour.strength;
  useEffect(() => {
    if (draft === null || draft === colour.strength) return;
    const timer = setTimeout(() => {
      onChange({...colour, strength: draft});
      setDraft(null); // once: a failed save is not retried, the slider shows the stored value
    }, 400);
    return () => clearTimeout(timer);
  }, [draft, colour, onChange]);
  const alike = useQuery({
    queryKey: ['colour-presets', photoId, master],
    queryFn: () => api<{alike: Alike}>(`/photos/${photoId}/colour/presets`),
    enabled: colour.enabled, // the buttons are off otherwise: spare the server the five fits
    staleTime: Infinity,
  });
  const {pick} = colour;
  const why = pick && pickReason(pick);
  const inEffect = pick && pickInEffect(colour, pick);

  return (
    <fieldset className="panel">
      <legend>{t('colour')}</legend>
      <label className="check">
        <input type="checkbox" checked={colour.enabled} onChange={(e) => onChange({...colour, enabled: e.target.checked})} />
        {t('colourOn')}
      </label>
      <PresetStrip colour={colour} alike={alike.data?.alike} onApply={(p) => switchTo(withPreset(colour, p))} onPeek={onPeek} />
      <label className="check">
        <input type="checkbox" checked={keepsTone(colour)} disabled={!colour.enabled} onChange={(e) => switchTo({...colour, keep_tone: e.target.checked})} />
        {t('keepTone')}
      </label>
      {pick && why && (
        <p>
          <small>
            {pick.preset ? t(inEffect ? 'picked' : 'pickedUnused', {preset: t(`preset_${pick.preset}`)}) : t(inEffect ? 'pickedNone' : 'pickedNoneUnused')} {t(why.key, why.values)}
          </small>{' '}
          {!inEffect && (
            <button type="button" className="btn" onClick={() => switchTo({...colour, ...pickSettings(pick, colour.preset), advanced: NO_ADVANCED})}>
              {t('backToAuto')}
            </button>
          )}
        </p>
      )}
      <label>
        {t('strength', {n: strength})}
        <input
          type="range"
          min={0}
          max={100}
          step={5}
          value={strength}
          disabled={!colour.enabled}
          onChange={(e) => {
            setDraft(Number(e.target.value));
            onLive?.({...colour, strength: Number(e.target.value)});
          }}
        />
      </label>
      <label className="check">
        <input
          type="checkbox"
          checked={colour.clahe}
          disabled={!colour.enabled}
          onChange={(e) => onChange({...colour, clahe: e.target.checked})}
        />
        {t('clahe')}
      </label>
      <ColourAdvanced photoId={photoId} colour={colour} gen={gen} onChange={onChange} onLive={onLive} />
    </fieldset>
  );
}

export type Dust = {enabled: boolean; approved: boolean; method: 'auto' | 'telea'; mask: boolean};

/** Dust removal for one photo: opt-in; detection runs as a job, then the mask is shown for
 * editing or approval, and only an approved mask is inpainted. */
export function DustControls({dust, editing, onChange, onEdit}: {dust: Dust; editing: boolean; onChange: (d: Omit<Dust, 'mask'>) => void; onEdit: () => void}) {
  const t = useTranslations('restore');
  const {enabled, approved, method} = dust;
  return (
    <fieldset className="panel">
      <legend>{t('dust')}</legend>
      <label className="check">
        <input type="checkbox" checked={enabled} onChange={(e) => onChange({enabled: e.target.checked, approved, method})} />
        {t('dustOn')}
      </label>
      <label>
        {t('method')}
        <select value={method} disabled={!enabled} onChange={(e) => onChange({enabled, approved, method: e.target.value as Dust['method']})}>
          <option value="auto">{t('methodAuto')}</option>
          <option value="telea">{t('methodTelea')}</option>
        </select>
      </label>
      {enabled && !dust.mask && <p aria-live="polite">{t('detecting')}</p>}
      {enabled && dust.mask && !editing && (
        <div className="toolbar">
          <button type="button" className="btn" onClick={onEdit}>
            {t('editMask')}
          </button>
          {!approved && (
            <button type="button" className="btn primary" onClick={() => onChange({enabled, approved: true, method})}>
              {t('approve')}
            </button>
          )}
          {approved && <span className="chip">✓ {t('approved')}</span>}
        </div>
      )}
    </fieldset>
  );
}

/** FR-17 warning: the photo looks like another one still here (compare them) or like one
 * exported earlier (only its hash and image vector are kept), with the reason: the image hash
 * matches, or the picture does (a turned, cropped or recoloured rescan). Never blocks anything. */
export function DuplicateChip({of, level, reason, comparing, onCompare}: {of: string; level: string; reason: string | null; comparing: boolean; onCompare: () => void}) {
  const t = useTranslations('restore');
  const other = useQuery({queryKey: ['photo', of], queryFn: () => api(`/photos/${of}`), retry: false});
  const what = level === 'duplicate' ? t('duplicate') : t('possibleDuplicate');
  const text = reason === 'embedding' ? t('duplicateByPicture', {what}) : reason === 'both' ? t('duplicateByBoth', {what}) : t('duplicateByHash', {what});
  if (other.isPending) return null;
  const full = other.isError ? t('exportedDuplicate', {what: text}) : text;
  return (
    <OverlayBadge role="status" short={t(level === 'duplicate' ? 'duplicateShort' : 'possibleDuplicateShort')} label={full}>
      {full}{' '}
      {other.isSuccess && (
        <button type="button" className="btn" aria-pressed={comparing} onClick={onCompare}>
          {t('compareDuplicate')}
        </button>
      )}
    </OverlayBadge>
  );
}
