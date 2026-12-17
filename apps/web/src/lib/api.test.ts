import {afterEach, describe, expect, test} from 'bun:test';
import {ApiError, apiAll, apiBytes, batchIds, MAX_BATCH} from './api';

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

describe('apiAll', () => {
  test('follows next_cursor until it ends and joins the items', async () => {
    const seen: string[] = [];
    globalThis.fetch = (async (input: RequestInfo | URL) => {
      const url = String(input);
      seen.push(url);
      const page = url.includes('cursor=b') ? {items: ['c'], next_cursor: null} : {items: ['a', 'b'], next_cursor: 'b'};
      return new Response(JSON.stringify(page), {status: 200});
    }) as typeof fetch;
    expect(await apiAll<string>('/photos?status=review')).toEqual({items: ['a', 'b', 'c']});
    expect(seen).toEqual(['/api/photos?status=review&limit=500', '/api/photos?status=review&limit=500&cursor=b']);
  });
});

test('batchIds refuses more than the API takes with a code', () => {
  const ids = Array.from({length: MAX_BATCH}, (_, i) => String(i));
  expect(batchIds(ids)).toEqual({ids});
  expect(() => batchIds([...ids, 'x'])).toThrow(new ApiError(0, 'too_many_selected'));
});
