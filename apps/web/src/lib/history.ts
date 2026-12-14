/** Bounded LIFO undo stack. */
export type History<T> = {
  push: (v: T) => void;
  undo: () => T | undefined;
  canUndo: () => boolean;
  clear: () => void;
};

export function createHistory<T>(limit: number): History<T> {
  const cap = Math.max(0, Math.floor(limit));
  const stack: T[] = [];
  return {
    push(v: T) {
      if (cap === 0) return;
      stack.push(v);
      if (stack.length > cap) stack.shift();
    },
    undo() {
      return stack.pop();
    },
    canUndo() {
      return stack.length > 0;
    },
    clear() {
      stack.length = 0;
    },
  };
}
