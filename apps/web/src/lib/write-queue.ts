/**
 * Details autosave: one FIFO for every metadata write of a panel. A write captures its value
 * and target ids when it is queued and runs after the previous one settled, so the last value
 * queued for a field is the last one sent. A field is written only when its value differs from
 * the last value queued for it (or its last write failed); nothing is compared against server
 * data that may not have re-rendered yet.
 */
export type WriteQueue = {
  /** The field's known value after a selection change (batch: leave unseeded). Clears its failure. */
  seed(field: string, value: unknown): void;
  /** Queue `run` for `field` unless `value` equals the last value queued and that write did not fail. */
  offer(field: string, value: unknown, run: () => Promise<boolean>): boolean;
  /** Queue a write whose result is unknown in advance (Undo): the fields' next offer always writes. */
  push(fields: string[], run: () => Promise<boolean>): void;
  /** Resolves when everything queued so far, and anything queued meanwhile, has settled. */
  idle(): Promise<void>;
  /** True when the last write of some field failed. */
  failed(): boolean;
  failedFields(): string[];
};

const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

export function createWriteQueue(): WriteQueue {
  const last = new Map<string, unknown>();
  const bad = new Set<string>();
  let tail: Promise<void> = Promise.resolve();
  const push = (fields: string[], run: () => Promise<boolean>) => {
    tail = tail.then(async () => {
      const ok = await run().catch(() => false);
      for (const f of fields) {
        if (ok) bad.delete(f);
        else bad.add(f);
      }
    });
  };
  return {
    seed(field, value) {
      last.set(field, value);
      bad.delete(field);
    },
    offer(field, value, run) {
      if (last.has(field) && !bad.has(field) && same(last.get(field), value)) return false;
      last.set(field, value);
      push([field], run);
      return true;
    },
    push(fields, run) {
      for (const f of fields) last.delete(f);
      push(fields, run);
    },
    async idle() {
      for (let t = tail; ; t = tail) {
        await t;
        if (t === tail) return;
      }
    },
    failed: () => bad.size > 0,
    failedFields: () => [...bad],
  };
}
