'use client';
import {useLocale, useTranslations} from 'next-intl';
import {useEffect, useRef, useState} from 'react';
import {VideoBadge} from '@/components/video-stage';
import {resolveFilmstripClick} from '@/lib/selection';
import {type Video, withLength} from '@/lib/video';

export type FilmstripItem = {id: string; thumb: string; video: Video | null};

/**
 * Horizontal thumbnail strip for the current Review/Ready list.
 * Supports plain click to open a photo, Shift/Ctrl-click multi-select on desktop,
 * and an explicit Select toggle button for touch/phone multi-select.
 */
export function Filmstrip({
  items,
  current,
  selected,
  onOpen,
  onSelect,
  selectMode = false,
  onSelectModeChange,
}: {
  items: FilmstripItem[];
  current: string;
  selected: string[];
  onOpen: (id: string) => void;
  onSelect: (ids: string[]) => void;
  selectMode?: boolean;
  onSelectModeChange?: (on: boolean) => void;
}) {
  const t = useTranslations('review');
  const locale = useLocale();
  const [anchor, setAnchor] = useState<string | null>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const itemRefs = useRef(new Map<string, HTMLButtonElement>());

  const ids = items.map((it) => it.id);
  const selectedSet = new Set(selected);
  const selecting = selectMode && items.length > 1;

  // Scroll only the horizontal strip container, never the page viewport
  useEffect(() => {
    const list = listRef.current;
    const el = itemRefs.current.get(current);
    if (!list || !el) return;
    const lr = list.getBoundingClientRect();
    const er = el.getBoundingClientRect();
    if (er.left < lr.left) list.scrollLeft -= lr.left - er.left + 8;
    else if (er.right > lr.right) list.scrollLeft += er.right - lr.right + 8;
  }, [current]);

  function handleClick(id: string, e: React.MouseEvent<HTMLButtonElement>) {
    const outcome = resolveFilmstripClick({
      ids,
      current,
      selected,
      clicked: id,
      mods: {shift: e.shiftKey, ctrl: e.ctrlKey || e.metaKey},
      anchor,
      selectMode: selecting,
    });
    setAnchor(outcome.anchor);
    if (outcome.kind === 'open') onOpen(outcome.id);
    else if (outcome.ids.length > 0 || selected.length > 0) onSelect(outcome.ids);
  }

  return (
    <div className="filmstrip" role="region" aria-label={t('filmstrip')}>
      {(items.length > 1 || selected.length > 0) && (
        <div className="filmstrip-bar">
          {items.length > 1 && onSelectModeChange && (
            <button
              type="button"
              className="btn filmstrip-select-btn"
              aria-pressed={selecting}
              onClick={() => onSelectModeChange(!selecting)}
            >
              {t(selecting ? 'doneSelecting' : 'select')}
            </button>
          )}
          {selected.length > 0 && (
            <>
              <span className="filmstrip-count">{t('selectedCount', {count: selected.length})}</span>
              {!selecting && (
                <button type="button" className="btn" onClick={() => onSelect([])}>
                  {t('clearSelection')}
                </button>
              )}
            </>
          )}
        </div>
      )}
      <ul ref={listRef} className="filmstrip-list">
        {items.map((item, idx) => {
          const isCurrent = item.id === current;
          const isSelected = selectedSet.has(item.id);
          return (
            <li key={item.id}>
              <button
                ref={(el) => {
                  if (el) itemRefs.current.set(item.id, el);
                  else itemRefs.current.delete(item.id);
                }}
                type="button"
                className={`filmstrip-item${isCurrent ? ' current' : ''}${isSelected ? ' selected' : ''}`}
                aria-current={isCurrent && selected.length === 0 ? 'true' : undefined}
                aria-pressed={selecting || selected.length > 0 ? isSelected : undefined}
                aria-label={
                  item.video
                    ? withLength(t(selecting ? 'pickVideo' : 'videoN', {n: idx + 1}), item.video, locale)
                    : t(selecting ? 'pick' : 'photoN', {n: idx + 1})
                }
                onClick={(e) => handleClick(item.id, e)}
              >
                {/* eslint-disable-next-line @next/next/no-img-element -- static export, API-served image */}
                <img src={item.thumb} alt="" draggable={false} loading="lazy" decoding="async" />
                {item.video && <VideoBadge video={item.video} />}
                {isSelected && <span className="filmstrip-dot" aria-hidden="true" />}
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
