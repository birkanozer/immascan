'use client';
import {useTranslations} from 'next-intl';
import {createContext, useContext, useEffect, useId, useRef} from 'react';

export type TabId = 'colour' | 'dust' | 'details' | 'faces' | 'crop';
export const TAB_IDS: readonly TabId[] = ['colour', 'dust', 'details', 'faces', 'crop'];

// the tool row's glyphs (decorative: each tab's name is its label)
// U+FE0E asks for the text form: no colour emoji on phones
const TAB_ICONS: Record<TabId, string> = {colour: '◐\uFE0E', dust: '✦\uFE0E', details: '✎\uFE0E', faces: '☺\uFE0E', crop: '⟳\uFE0E'};

export const isTabId = (value: string): value is TabId => (TAB_IDS as readonly string[]).includes(value);

export type BeforeLeaveHandler = () => boolean | Promise<boolean>;

export type EditorContextValue = {
  /** Runs registered leave guards; returns false if leaving should be blocked (e.g. invalid date). */
  beforeLeave: () => Promise<boolean>;
  /** Registers a leave guard (consumed by Details autosave). Returns an unregister callback. */
  registerBeforeLeave: (fn: BeforeLeaveHandler) => () => void;
};

export const EditorContext = createContext<EditorContextValue>({
  beforeLeave: async () => true,
  registerBeforeLeave: () => () => {},
});

export function useEditor() {
  return useContext(EditorContext);
}

/** Register a beforeLeave handler from any child panel inside the Review shell. */
export function useBeforeLeave(fn: BeforeLeaveHandler) {
  const {registerBeforeLeave} = useEditor();
  const ref = useRef(fn);
  useEffect(() => {
    ref.current = fn;
  });
  useEffect(() => registerBeforeLeave(() => ref.current()), [registerBeforeLeave]);
}

/**
 * Accessible ARIA tablist and tab panels for the Review editor tools.
 * Supports roving tabindex, ArrowLeft/ArrowRight/Home/End keyboard navigation, and keeps
 * disabled tabs focusable with aria-disabled so screen readers can reach the one-photo hint.
 */
export function EditorTabs({
  active,
  onChange,
  disabled,
  hidden,
  children,
}: {
  active: TabId;
  onChange: (t: TabId) => void | Promise<boolean | void>;
  disabled?: TabId[];
  hidden?: readonly TabId[];
  children: Record<TabId, React.ReactNode>;
}) {
  const t = useTranslations('review');
  const baseId = useId();
  const hintId = `${baseId}-hint`;
  const disabledSet = new Set(disabled ?? []);
  const ids = TAB_IDS.filter((id) => !hidden?.includes(id));
  const tabRefs = useRef<Partial<Record<TabId, HTMLButtonElement | null>>>({});
  const pendingFocus = useRef<TabId | null>(null);

  useEffect(() => {
    if (pendingFocus.current === active) {
      tabRefs.current[active]?.focus();
      pendingFocus.current = null;
    }
  }, [active]);

  function activate(target: TabId, moveFocus: boolean) {
    if (disabledSet.has(target) || target === active) return;
    pendingFocus.current = moveFocus ? target : null;
    const res = onChange(target);
    Promise.resolve(res).then((ok) => {
      if (ok === false && pendingFocus.current === target) {
        pendingFocus.current = null;
      }
    });
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLButtonElement>, current: TabId) {
    const idx = ids.indexOf(current);
    let target: TabId | null = null;
    if (e.key === 'ArrowRight') target = ids[(idx + 1) % ids.length];
    else if (e.key === 'ArrowLeft') target = ids[(idx - 1 + ids.length) % ids.length];
    else if (e.key === 'Home') target = ids[0];
    else if (e.key === 'End') target = ids[ids.length - 1];
    else return;

    e.preventDefault();
    e.stopPropagation(); // never let tablist arrows browse photos
    if (disabledSet.has(target)) {
      // Disabled tabs remain focusable so their aria-disabled and hint are reachable, without activating
      pendingFocus.current = null;
      tabRefs.current[target]?.focus();
    } else if (target === active) {
      pendingFocus.current = null;
      tabRefs.current[target]?.focus();
    } else {
      activate(target, true);
    }
  }

  return (
    <div className="editor-tabs">
      <div
        className="editor-tablist"
        role="tablist"
        aria-label={t('tabsLabel')}
        onBlur={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget)) pendingFocus.current = null;
        }}
      >
        {ids.map((id) => {
          const isSelected = active === id;
          const isDisabled = disabledSet.has(id);
          return (
            <button
              key={id}
              ref={(el) => {
                tabRefs.current[id] = el;
              }}
              type="button"
              role="tab"
              id={`${baseId}-tab-${id}`}
              aria-selected={isSelected}
              aria-controls={`${baseId}-panel-${id}`}
              aria-disabled={isDisabled || undefined}
              aria-describedby={isDisabled ? hintId : undefined}
              tabIndex={isSelected ? 0 : -1}
              title={isDisabled ? t('oneAtATime') : undefined}
              className="editor-tab"
              onClick={() => activate(id, false)}
              onKeyDown={(e) => onKeyDown(e, id)}
            >
              <span className="editor-tab-icon" aria-hidden="true">
                {TAB_ICONS[id]}
              </span>
              <span className="editor-tab-name">{t(`tabs.${id}`)}</span>
            </button>
          );
        })}
      </div>
      {disabledSet.size > 0 && (
        <p id={hintId} className="editor-tabs-hint">
          <small>{t('oneAtATime')}</small>
        </p>
      )}
      {ids.map((id) => {
        const isActive = active === id;
        return (
          <div
            key={id}
            role="tabpanel"
            id={`${baseId}-panel-${id}`}
            aria-labelledby={`${baseId}-tab-${id}`}
            hidden={!isActive}
            tabIndex={isActive ? 0 : undefined}
            className="editor-tabpanel"
          >
            {children[id]}
          </div>
        );
      })}
    </div>
  );
}
