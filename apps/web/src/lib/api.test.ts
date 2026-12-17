import {afterEach, describe, expect, test} from 'bun:test';
import {ApiError, apiBytes} from './api';

const origFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = origFetch;
});

describe('apiBytes AbortSignal', () => {
  test('forwards AbortSignal to fetch and propagates abort instead of ApiError(network)', async () => {
    let seenSignal: AbortSignal | null | undefined;
    globalThis.fetch = (async (_input: RequestInfo | URL, init?: RequestInit) => {
      seenSignal = init?.signal;
      if (init?.signal?.aborted) {
        throw new DOMException('Aborted', 'AbortError');
      }
      return new Response(new Uint8Array([1, 2, 3]), {status: 200});
    }) as typeof fetch;

    const ac = new AbortController();
    const ok = await apiBytes('/photos/p1/colour/preview', 'POST', {enabled: true}, ac.signal);
    expect(seenSignal).toBe(ac.signal);
    expect([...ok.bytes]).toEqual([1, 2, 3]);

    ac.abort();
    try {
      await apiBytes('/photos/p1/colour/preview', 'POST', {enabled: true}, ac.signal);
      expect.unreachable('expected abort to reject');
    } catch (err) {
      expect(err).not.toBeInstanceOf(ApiError);
      expect((err as DOMException).name).toBe('AbortError');
    }
  });
});
