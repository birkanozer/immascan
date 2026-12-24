'use client';
import {useTranslations} from 'next-intl';
import {Err} from '@/components/err';
import type {Face, FaceAct, Person} from '@/lib/faces';
import {FaceNaming} from './face-naming';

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
  act: FaceAct;
};

export function FacePanel({faces, people, selected, onSelect, label, error, draw, onDraw, onAdd, onRedetect, onDelete, canUndo, onUndo, act}: Props) {
  const t = useTranslations('faces');
  const face = faces.find((f) => f.id === selected);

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
      <Err error={error} />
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
      <FaceNaming face={face} people={people} act={act} onDelete={() => onDelete(face!.id)} />
    </div>
  );
}
