export type PlaceEnterAction =
  | {kind: 'pick'; index: number}
  | {kind: 'flush'; query: string}
  | {kind: 'searchOnline'}
  | {kind: 'noop'};

/**
 * Decide what pressing Enter in the place search combobox should do so a stale debounced
 * query's top hit is never picked for newly typed text.
 */
export function placeEnterAction({
  typed,
  query,
  activeIndex,
  resultCount,
  resultsReady,
  nominatim,
  onlineFor,
}: {
  typed: string;
  query: string;
  activeIndex: number;
  resultCount: number;
  resultsReady: boolean;
  nominatim: boolean;
  onlineFor: string | null;
}): PlaceEnterAction {
  const trimmed = typed.trim();
  if (trimmed.length < 2) {
    if (query !== trimmed) return {kind: 'flush', query: trimmed};
    if (activeIndex >= 0 && activeIndex < resultCount) return {kind: 'pick', index: activeIndex};
    return {kind: 'noop'};
  }
  if (query !== trimmed) return {kind: 'flush', query: trimmed};
  if (!resultsReady) return {kind: 'flush', query: trimmed};
  if (activeIndex >= 0 && activeIndex < resultCount) return {kind: 'pick', index: activeIndex};
  if (resultCount > 0) return {kind: 'pick', index: 0};
  if (nominatim && onlineFor !== trimmed) return {kind: 'searchOnline'};
  return {kind: 'noop'};
}
