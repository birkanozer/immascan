'use client';
import {useQuery} from '@tanstack/react-query';
import {useLocale, useTranslations} from 'next-intl';
import {useRef, useState} from 'react';
import {api} from '@/lib/api';
import {birthBody, emptyBirth, formatBirth} from '@/lib/birth-date';
import {errorKey} from '@/lib/errors';
import {type Face, type Person, percent, type Stage, stages, type Suggestion} from '@/lib/faces';
import {BirthDateFields} from './birth-date-fields';

type Props = {
  faces: Face[];
  people: Person[];
  selected: string | null;
  onSelect: (id: string | null) => void;
  label: (f: Face, i: number) => string;
  error: string | null;
  draw: boolean;
  onDraw: () => void;
  onAdd: () => void;
  onRedetect: () => void;
  onDelete: (id: string) => void;
  canUndo: boolean;
  onUndo: () => void;
  act: <T>(work: () => Promise<T>) => Promise<T | undefined>;
};

export function FacePanel({faces, people, selected, onSelect, label, error, draw, onDraw, onAdd, onRedetect, onDelete, canUndo, onUndo, act}: Props) {
  const t = useTranslations('faces');
  const te = useTranslations();
  const locale = useLocale();
  const face = faces.find((f) => f.id === selected);
  const [dismissed, setDismissed] = useState<Set<string>>(new Set());
  const [name, setName] = useState('');
  const [birth, setBirth] = useState(emptyBirth);
  const suggestions = useQuery({
    queryKey: ['suggestions', face?.id, face?.sample_id],
    queryFn: () => api<Suggestion[]>(`/faces/${face!.id}/suggestions`),
    enabled: !!face && !face.person_id && !face.auto_person_id, // a drawn or moved box has no name either; a guess shows instead
  });
  // A closed select fires `change` for every arrow press, so a keyboard user would store the first
  // person passed on the way: with the keyboard the choice is saved on Enter or blur only.
  const keyboard = useRef(false);
  const [pick, setPick] = useState<{face: string; id: string} | null>(null);
  const picked = pick && pick.face === face?.id ? pick.id : null;
  const patch = (body: object) => act(() => api(`/faces/${face!.id}`, 'PATCH', body));
  const commitPick = (id: string) => {
    setPick(null);
    if (id !== (face?.person_id ?? '')) patch({person_id: id || null});
  };
  const shown = (suggestions.data ?? []).filter((s) => !dismissed.has(`${face?.id}:${s.person_id}`));
  const nameOf = (id: string) => people.find((p) => p.id === id)?.name ?? '';

  return (
    <div className="face-panel panel">
      <h2>{t('title')}</h2>
      <div className="toolbar">
        <button type="button" className="btn" onClick={onAdd}>
          {t('add')} (F)
        </button>
        <button type="button" className="btn" aria-pressed={draw} onClick={onDraw}>
          {t('draw')}
        </button>
        <button type="button" className="btn" onClick={onRedetect}>
          {t('redetect')}
        </button>
        <button
          type="button"
          className="btn"
          aria-disabled={!canUndo || undefined}
          onClick={() => {
            if (canUndo) onUndo();
          }}
          aria-keyshortcuts="Control+Z"
        >
          {t('undo')}
        </button>
      </div>
      {error && <p role="alert">{te(errorKey(error))}</p>}
      {faces.length === 0 ? (
        <p>{t('none')}</p>
      ) : (
        <ul className="face-list">
          {faces.map((f, i) => (
            <li key={f.id}>
              <button type="button" className="btn" aria-pressed={f.id === selected} onClick={() => onSelect(f.id)}>
                {label(f, i)}
                {f.confirmed && f.person_id ? ' ✓' : ''}
              </button>
            </li>
          ))}
        </ul>
      )}
      {face && (
        <div className="face-detail">
          {!face.person_id && face.auto_person_id && (
            <p className="chip" role="status">
              {t('autoTagged', {name: nameOf(face.auto_person_id)})}{' '}
              <button type="button" className="btn primary" onClick={() => patch({person_id: face.auto_person_id})}>
                {t('confirmAuto')}
              </button>{' '}
              <button type="button" className="btn" onClick={() => patch({person_id: null})}>
                {t('rejectAuto')}
              </button>
            </p>
          )}
          {shown.length > 0 && (
            <>
              <h3>{t('suggestions')}</h3>
              <ul className="chips">
                {shown.map((s) => (
                  <li key={s.person_id}>
                    <button type="button" className="chip" onClick={() => patch({person_id: s.person_id})}>
                      {nameOf(s.person_id)} {percent(s.score)}% ({t(s.band)})
                    </button>
                    <button
                      type="button"
                      className="btn"
                      aria-label={t('dismiss', {name: nameOf(s.person_id)})}
                      onClick={() => setDismissed(new Set(dismissed).add(`${face.id}:${s.person_id}`))}
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            </>
          )}
          <label>
            {t('person')}
            <select
              value={picked ?? face.person_id ?? ''}
              onPointerDown={() => (keyboard.current = false)}
              onKeyDown={(e) => {
                keyboard.current = true;
                if (e.key === 'Enter' && picked !== null) commitPick(picked);
              }}
              onBlur={() => picked !== null && commitPick(picked)}
              onChange={(e) => (keyboard.current ? setPick({face: face.id, id: e.target.value}) : commitPick(e.target.value))}
            >
              <option value="">{t('unnamedOption')}</option>
              {people.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                  {p.birth_year ? ` (${formatBirth(p, locale)})` : ''}
                </option>
              ))}
            </select>
          </label>
          {face.person_id && !face.confirmed && (
            <button type="button" className="btn" onClick={() => patch({confirmed: true})}>
              {t('confirm')}
            </button>
          )}
          <form
            className="row"
            onSubmit={async (e) => {
              e.preventDefault();
              const person = await act(() =>
                api<Person>('/people', 'POST', {name, ...birthBody(birth)}),
              );
              if (person) {
                setName('');
                setBirth(emptyBirth);
                await patch({person_id: person.id});
              }
            }}
          >
            <label>
              {t('newPerson')}
              <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={200} />
            </label>
            <BirthDateFields value={birth} onChange={setBirth} />
            <button type="submit" className="btn">
              {t('createAssign')}
            </button>
          </form>
          <label>
            {t('stage')}
            <select value={face.stage} onChange={(e) => patch({stage: e.target.value as Stage})}>
              {stages.map((s) => (
                <option key={s} value={s}>
                  {t(`stages.${s}`)}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            className="btn"
            onClick={() => onDelete(face.id)}
          >
            {t('delete')}
          </button>
        </div>
      )}
    </div>
  );
}
