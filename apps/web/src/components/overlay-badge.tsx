'use client';
import {type ReactNode, useEffect, useId, useRef, useState} from 'react';

/** A warning chip on the Review photo. On a desktop it shows its whole text (`children`); on a phone
 * (< 900 px, CSS) only a short pill (`short`) shows, and a tap, Enter or Space opens the whole text
 * with its actions under it; Escape or a tap elsewhere (another pill too) closes it. `label`: the
 * whole warning as text, the pill's accessible name. */
export function OverlayBadge({short, label, role, children}: {short: string; label: string; role?: 'status'; children: ReactNode}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const root = useRef<HTMLSpanElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => !root.current?.contains(e.target as Node) && setOpen(false);
    // capture: the chips row stops the bubbling pointerdown, so a tap on another pill would not close this one
    document.addEventListener('pointerdown', away, true);
    return () => document.removeEventListener('pointerdown', away, true);
  }, [open]);
  return (
    <span
      ref={root}
      role={role}
      className={open ? 'chip overlay-badge open' : 'chip overlay-badge'}
      onKeyDown={(e) => {
        if (e.key !== 'Escape' || !open) return;
        e.stopPropagation(); // the page's Escape clears a multi-select
        setOpen(false);
        toggle.current?.focus();
      }}
    >
      <button ref={toggle} type="button" className="overlay-badge-toggle" aria-label={label} aria-expanded={open} aria-controls={id} onClick={() => setOpen((o) => !o)}>
        ⚠ {short}
      </button>
      <span id={id} className="overlay-badge-body">
        ⚠ {children}
      </span>
    </span>
  );
}
