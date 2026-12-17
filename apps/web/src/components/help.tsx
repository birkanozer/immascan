'use client';
import {useTranslations} from 'next-intl';
import {useEffect, useRef, useState} from 'react';

/** The (i) next to a setting: its help as a tooltip on hover, tap and keyboard focus; Escape or a
 * tap elsewhere closes it. The text stays in the DOM under `id` (hidden while closed), so a field
 * keeps it as its description through `aria-describedby={id}`. Place it in a `.label-row`, which
 * anchors the popup to the field's width (no overflow on a phone). */
export function Help({id, text}: {id: string; text: string}) {
  const t = useTranslations('help');
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!open) return;
    const key = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      e.preventDefault(); // only the tooltip closes, not a dialog around it
      setOpen(false);
    };
    const down = (e: PointerEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('keydown', key);
    document.addEventListener('pointerdown', down);
    return () => {
      document.removeEventListener('keydown', key);
      document.removeEventListener('pointerdown', down);
    };
  }, [open]);
  return (
    <span ref={ref} className="help" onMouseEnter={() => setOpen(true)} onMouseLeave={() => !ref.current?.contains(document.activeElement) && setOpen(false)}>
      <button
        type="button"
        className="help-btn"
        aria-label={t('label')}
        aria-describedby={id}
        onFocus={() => setOpen(true)}
        onBlur={() => setOpen(false)}
        onClick={() => setOpen(true)}
      >
        <span aria-hidden="true">i</span>
      </button>
      <span role="tooltip" id={id} className="help-tip" hidden={!open}>
        {text}
      </span>
    </span>
  );
}
