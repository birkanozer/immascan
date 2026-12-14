'use client';
import {useQuery} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useEffect, useState} from 'react';
import {api} from '@/lib/api';
import {type Advanced, type AutoPick, keepsTone, NO_ADVANCED, PRESETS, type Preset, pickInEffect, pickReason, pickSettings} from '@/lib/colour';
import {ColourAdvanced} from './colour-advanced';

export type Colour = {enabled: boolean; strength: number; clahe: boolean; advanced: Advanced; preset: Preset; keep_tone: boolean | null; pick: AutoPick | null};

/** Colour restoration controls for one photo. The strength slider saves after a pause, so a
 * drag queues one render, not one per step; `onLive` gets every unsaved value at once, for the
 * in-browser preview. */
export function ColourControls({
  photoId,
  colour,
  onChange,
  onLive,
}: {
  photoId: string;
  colour: Colour;
  onChange: (c: Colour) => void;
  onLive?: (c: Colour) => void;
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
      <label>
        {t('preset')}
        {/* a preset is the starting values of the Advanced steps: switching drops the overrides */}
        <select value={colour.preset} disabled={!colour.enabled} onChange={(e) => switchTo({...colour, preset: e.target.value as Preset, keep_tone: null, advanced: NO_ADVANCED})}>
          {PRESETS.map((p) => (
            <option key={p} value={p}>
              {t(`preset_${p}`)}
            </option>
          ))}
        </select>
      </label>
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
  return (
    <span className="chip" role="status">
      ⚠ {other.isError ? t('exportedDuplicate', {what: text}) : text}{' '}
      {other.isSuccess && (
        <button type="button" className="btn" aria-pressed={comparing} onClick={onCompare}>
          {t('compareDuplicate')}
        </button>
      )}
    </span>
  );
}
