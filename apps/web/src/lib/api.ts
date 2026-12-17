// Same-origin in production (FastAPI serves the export); proxied by `next dev` rewrites in dev.
export class ApiError extends Error {
  constructor(
    readonly status: number,
    /** problem+json `detail`: a machine code, never shown to the user as text */
    readonly code: string | null,
    /** the problem document's other members (ids and codes, e.g. `missing_path`) */
    readonly problem: Record<string, unknown> = {},
  ) {
    super(code ?? String(status));
  }
}

const raw = (body: unknown) => body instanceof FormData || body instanceof Blob;

export async function api<T = unknown>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const res = await call(path, method, body);
  return res.status === 204 ? (undefined as T) : res.json();
}

/** Every page of a cursor-paged list (`path` has a query string): `{items}` as one list.
 * shortcut: loads the whole list at once (500 rows a request), fine for a staging area of a few
 * thousand photos; Review's poll while renders are pending slows with the size (`reviewPollMs`,
 * about one request a second). Switch to an infinite query (or poll only pending photos) if lists
 * grow far past that. */
export async function apiAll<T>(path: string): Promise<{items: T[]}> {
  const items: T[] = [];
  let cursor = '';
  do {
    const page = await api<{items: T[]; next_cursor: string | null}>(`${path}&limit=500${cursor && `&cursor=${encodeURIComponent(cursor)}`}`);
    items.push(...page.items);
    cursor = page.next_cursor ?? '';
  } while (cursor);
  return {items};
}

/** The most ids one batch request takes (the API's limit). */
export const MAX_BATCH = 500;

/** `{ids}` for a batch request; more than the API takes is refused here with a clear code. */
export function batchIds(ids: string[]): {ids: string[]} {
  if (ids.length > MAX_BATCH) throw new ApiError(0, 'too_many_selected');
  return {ids};
}

/** Like `api`, for an answer that is raw bytes (the colour table): the bytes and the headers. */
export async function apiBytes(
  path: string,
  method = 'GET',
  body?: unknown,
  signal?: AbortSignal,
): Promise<{bytes: Uint8Array; headers: Headers}> {
  const res = await call(path, method, body, signal);
  return {bytes: new Uint8Array(await res.arrayBuffer()), headers: res.headers};
}

async function call(path: string, method: string, body: unknown, signal?: AbortSignal): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      method,
      credentials: 'include',
      signal,
      // FormData sets its own multipart Content-Type (with the boundary); a Blob goes as is
      headers: {'X-ImmaScan': '1', ...(body === undefined || raw(body) ? {} : {'Content-Type': 'application/json'})},
      body: body === undefined || raw(body) ? (body as BodyInit | undefined) : JSON.stringify(body),
    });
  } catch (err) {
    if (signal?.aborted) throw err;
    throw new ApiError(0, 'network');
  }
  if (!res.ok) {
    const problem = await res.json().catch(() => null);
    throw new ApiError(res.status, typeof problem?.detail === 'string' ? problem.detail : null, problem ?? {});
  }
  return res;
}
