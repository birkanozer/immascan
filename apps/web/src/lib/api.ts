// Same-origin in production (FastAPI serves the export); proxied by `next dev` rewrites in dev.
export class ApiError extends Error {
  constructor(
    readonly status: number,
    /** problem+json `detail`: a machine code, never shown to the user as text */
    readonly code: string | null,
  ) {
    super(code ?? String(status));
  }
}

const raw = (body: unknown) => body instanceof FormData || body instanceof Blob;

export async function api<T = unknown>(path: string, method = 'GET', body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      method,
      credentials: 'include',
      // FormData sets its own multipart Content-Type (with the boundary); a Blob goes as is
      headers: {'X-ImmaScan': '1', ...(body === undefined || raw(body) ? {} : {'Content-Type': 'application/json'})},
      body: body === undefined || raw(body) ? (body as BodyInit | undefined) : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, 'network');
  }
  if (!res.ok) {
    const problem = await res.json().catch(() => null);
    throw new ApiError(res.status, typeof problem?.detail === 'string' ? problem.detail : null);
  }
  return res.status === 204 ? (undefined as T) : res.json();
}
