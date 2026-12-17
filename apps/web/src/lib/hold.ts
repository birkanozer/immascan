/** A press longer than this on a preset previews it (a peek) instead of applying it. */
export const HOLD_MS = 300;

type Timers = {set: (fn: () => void, ms: number) => unknown; clear: (id: unknown) => void};
const realTimers: Timers = {set: (fn, ms) => setTimeout(fn, ms), clear: (id) => clearTimeout(id as ReturnType<typeof setTimeout>)};

/** Tap or hold on one button. `down` starts a press; after HOLD_MS `onHold` fires. `up` ends it and
 * says whether it was a tap (apply) or a hold (the click that follows must not apply); `cancel`
 * (pointer left, strip scrolled, focus lost) ends it as neither. `onEnd` fires once after a hold. */
export function createHold(onHold: () => void, onEnd: () => void, timers: Timers = realTimers) {
  let timer: unknown = null;
  let held = false;
  const stop = (): 'tap' | 'hold' | 'none' => {
    const was = held ? 'hold' : timer !== null ? 'tap' : 'none';
    if (timer !== null) timers.clear(timer);
    timer = null;
    if (held) {
      held = false;
      onEnd();
    }
    return was;
  };
  return {
    down() {
      stop();
      timer = timers.set(() => {
        timer = null;
        held = true;
        onHold();
      }, HOLD_MS);
    },
    up: stop,
    cancel() {
      stop();
    },
  };
}
