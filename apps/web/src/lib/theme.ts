/** Colour theme: `system` follows the OS (`prefers-color-scheme`); `light` and `dark` force it. */
export type Theme = 'system' | 'light' | 'dark';
export const THEMES: Theme[] = ['system', 'light', 'dark'];
export const THEME_KEY = 'immascan.theme';

export function readTheme(): Theme {
  try {
    const v = localStorage.getItem(THEME_KEY);
    return v === 'light' || v === 'dark' ? v : 'system';
  } catch {
    return 'system';
  }
}

/** Every same-origin `@media (prefers-color-scheme: …)` rule (globals.css, the PrimeReact dark
 * theme) is switched on or off for a forced theme, or given its own condition back for `system`.
 * Self-contained: the layout also runs it from its source as the pre-paint script.
 * shortcut: a compound query (colour scheme `and` something else) is left to the OS; none exists. */
export function applyTheme(theme: string): void {
  type Rule = {media?: {mediaText: string}; cssRules?: ArrayLike<Rule>; styleSheet?: {cssRules: ArrayLike<Rule>} | null};
  const w = window as unknown as {immascanMedia?: WeakMap<object, string>};
  const saved = (w.immascanMedia ??= new WeakMap());
  const walk = (rules: ArrayLike<Rule>) => {
    for (const rule of Array.from(rules)) {
      if (rule.media) {
        const original = saved.get(rule) ?? rule.media.mediaText;
        saved.set(rule, original);
        const m = /^\s*(not\s+)?\(\s*prefers-color-scheme\s*:\s*(dark|light)\s*\)\s*$/i.exec(original);
        let text = original;
        if (m && theme !== 'system') {
          const darkRule = (m[2].toLowerCase() === 'dark') !== Boolean(m[1]);
          text = darkRule === (theme === 'dark') ? 'all' : 'not all';
        }
        if (rule.media.mediaText !== text) rule.media.mediaText = text;
      }
      if (rule.cssRules) walk(rule.cssRules);
      if (rule.styleSheet) walk(rule.styleSheet.cssRules);
    }
  };
  for (const sheet of Array.from(document.styleSheets as unknown as ArrayLike<{cssRules: ArrayLike<Rule>}>)) {
    try {
      walk(sheet.cssRules);
    } catch {
      // a sheet from another origin: not ours
    }
  }
}
