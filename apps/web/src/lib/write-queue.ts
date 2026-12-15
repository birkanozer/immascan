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
  /** Update a field's seed from a fresh server value when no write is pending for it. */
  reseed(field: string, value: unknown): boolean;
  /** Queue `run` for `field` unless `value` equals the last value queued and that write did not fail. */
  offer(field: string, value: unknown, run: () => Promise<boolean>): boolean;
  /** Queue a write whose result is unknown in advance (Undo): the fields' next offer always writes. */
  push(fields: string[], run: () => Promise<boolean>): void;
  /** Retry failed writes (matching `filter`, or all) once. A retry that still fails settles so
   *  navigation is never blocked forever, and unseeds its field so a later offer still writes. */
  retryFailed(filter?: (field: string) => boolean): Promise<boolean>;
  /** Resolves when everything queued so far, and anything queued meanwhile, has settled. */
  idle(): Promise<void>;
  /** True when the last write of some field failed and has not settled yet. */
  failed(): boolean;
  failedFields(): string[];
};

type FailedEntry = {fields: string[]; run: () => Promise<boolean>};

export const sameValue = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

/** Re-seed only the fields whose server value changed since `prev` (e.g. after AlbumMove). */
export function syncServerSeeds<K extends string>(
  queue: Pick<WriteQueue, 'reseed'>,
  prev: Partial<Record<K, unknown>>,
  next: Record<K, unknown>,
): void {
  for (const field of Object.keys(next) as K[]) {
    if (!sameValue(prev[field], next[field])) {
      queue.reseed(field, next[field]);
    }
  }
}

export function createWriteQueue(): WriteQueue {
  const last = new Map<string, unknown>();
  const bad = new Map<string, FailedEntry>();
  const pending = new Map<string, number>();
  const seq = new Map<string, number>();
  let tail: Promise<void> = Promise.resolve();

  const enqueue = (fields: string[], run: () => Promise<boolean>, settleOnFailure = false): Promise<boolean> => {
    const mySeq = new Map<string, number>();
    for (const f of fields) {
      bad.delete(f);
      pending.set(f, (pending.get(f) ?? 0) + 1);
      const nextSeq = (seq.get(f) ?? 0) + 1;
      seq.set(f, nextSeq);
      mySeq.set(f, nextSeq);
    }
    const entry: FailedEntry = {fields: [...fields], run};
    const done = tail.then(async () => {
      let ok = false;
      try {
        ok = await run().catch(() => false);
      } finally {
        for (const f of fields) {
          const left = (pending.get(f) ?? 1) - 1;
          if (left <= 0) pending.delete(f);
          else pending.set(f, left);
          if (seq.get(f) !== mySeq.get(f)) continue;
          if (ok) {
            bad.delete(f);
          } else if (settleOnFailure) {
            bad.delete(f);
            last.delete(f);
          } else {
            bad.set(f, entry);
          }
        }
      }
      return ok;
    });
    tail = done.then(() => undefined);
    return done;
  };

  return {
    seed(field, value) {
      last.set(field, value);
      bad.delete(field);
    },
    reseed(field, value) {
      if ((pending.get(field) ?? 0) > 0) return false;
      last.set(field, value);
      bad.delete(field);
      return true;
    },
    offer(field, value, run) {
      if (last.has(field) && !bad.has(field) && sameValue(last.get(field), value)) return false;
      last.set(field, value);
      void enqueue([field], run);
      return true;
    },
    push(fields, run) {
      for (const f of fields) last.delete(f);
      void enqueue(fields, run);
    },
    async retryFailed(filter) {
      const seen = new Set<FailedEntry>();
      const toRetry: FailedEntry[] = [];
      for (const [f, entry] of bad.entries()) {
        if (filter && !filter(f)) continue;
        if (seen.has(entry)) continue;
        seen.add(entry);
        toRetry.push(entry);
      }
      if (toRetry.length === 0) return true;
      const runs = toRetry.map((entry) => enqueue(entry.fields, entry.run, true));
      const results = await Promise.all(runs);
      return results.every(Boolean);
    },
    async idle() {
      for (let t = tail; ; t = tail) {
        await t;
        if (t === tail) return;
      }
    },
    failed: () => bad.size > 0,
    failedFields: () => [...bad.keys()],
  };
}
