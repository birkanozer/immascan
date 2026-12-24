/** Minimal DOM-like surface for keyboard shortcut target checks (testable without a DOM). */
export type KeyTargetLike = {
  matches?: (selector: string) => boolean;
  closest?: (selector: string) => unknown;
  isContentEditable?: boolean;
};

const TEXT_CONTROLS = 'input:not([type=range]), textarea, select';
const MAP_CONTAINER = '.map, [role="application"]';
const ARROW_CONTROLS =
  'video, .video-strip, input, textarea, select, [role="slider"], [role="spinbutton"], [role="combobox"], [role="listbox"], [role="tab"], [role="tablist"], [role="radio"], [role="radiogroup"], [role="menu"], [role="menuitem"], [role="tree"], [role="grid"]';

function asTarget(target: EventTarget | KeyTargetLike | null): KeyTargetLike | null {
  return target && typeof target === 'object' ? (target as KeyTargetLike) : null;
}

/** True when `target` is a text-entry or select control where plain global shortcuts must not fire. */
export function isTypingTarget(target: EventTarget | KeyTargetLike | null): boolean {
  const el = asTarget(target);
  if (!el) return false;
  if (el.isContentEditable) return true;
  return Boolean(el.matches?.(TEXT_CONTROLS));
}

/** True when `target` is inside an interactive map / application widget (e.g. MapLibre canvas). */
export function isInsideMap(target: EventTarget | KeyTargetLike | null): boolean {
  const el = asTarget(target);
  return Boolean(el?.closest?.(MAP_CONTAINER));
}

/** True when a global page shortcut handler should ignore this keyboard event altogether. */
export function shouldIgnoreGlobalKey(e: {
  defaultPrevented: boolean;
  target: EventTarget | KeyTargetLike | null;
}): boolean {
  return e.defaultPrevented || isTypingTarget(e.target) || isInsideMap(e.target);
}

/** True when a global Left/Right photo-switch handler should ignore an arrow key event because
 *  the focused control (map, input, select, slider, tab, combobox, etc.) owns arrow keys. */
export function shouldIgnoreArrowNav(e: {
  key: string;
  defaultPrevented: boolean;
  target: EventTarget | KeyTargetLike | null;
}): boolean {
  if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return false;
  if (shouldIgnoreGlobalKey(e)) return true;
  const el = asTarget(e.target);
  return Boolean(el?.matches?.(ARROW_CONTROLS));
}
