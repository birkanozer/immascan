'use client';
import {useQuery} from '@tanstack/react-query';
import {useLocale, useTranslations} from 'next-intl';
import {useRef, useState} from 'react';
import {api} from '@/lib/api';
import {birthBody, emptyBirth, formatBirth} from '@/lib/birth-date';
import {type Face, type FaceAct, type Person, percent, type Stage, stages, type Suggestion} from '@/lib/faces';
import {BirthDateFields} from './birth-date-fields';

/** What a face is called in a list: "Face 2: Ayşe (auto)". */
export function useFaceNames(people: Person[] = []) {
  const t = useTranslations('faces');
  const nameOf = (f: Face) => people.find((p) => p.id === (f.person_id ?? f.auto_person_id))?.name;
  const isAuto = (f: Face) => !f.person_id && !!f.auto_person_id;
  const label = (f: Face, i: number) => {
    const name = nameOf(f);
    if (name && isAuto(f)) return t('faceAuto', {n: i + 1, name});
    return name ? t('faceNamed', {n: i + 1, name}) : t('faceUnnamed', {n: i + 1});
  };
  return {nameOf, isAuto, label};
}

/** Who a face is: the automatic guess, suggestions, the list of people, a new person, the life stage; nothing without a face. */
export function FaceNaming({face, people, act, onDelete}: {face: Face | undefined; people: Person[]; act: FaceAct; onDelete: () => void}) {
  const t = useTranslations('faces');
  const locale = useLocale();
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

  if (!face) return null;
  return (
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
      <button type="button" className="btn danger" onClick={onDelete}>
        {t(face.seconds === null ? 'delete' : 'notAFace')}
      </button>
    </div>
  );
}
