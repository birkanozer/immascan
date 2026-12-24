export const kinds = ['folder', 'smb', 'ftp', 'sftp', 'immich'] as const;
export type Kind = (typeof kinds)[number];
/** The picker starts here: plain FTP sends the password in clear. */
export const defaultKind: Kind = 'sftp';

export const clearText = (kind: Kind, values: Record<string, string | boolean>) => kind === 'ftp' && !values.tls;

type Field = {name: string; type: 'text' | 'number' | 'bool'; required?: boolean; default?: string | number | boolean};

/** The config fields of each target kind (the secret is a separate write-only input). */
export const fields: Record<Kind, Field[]> = {
  folder: [{name: 'path', type: 'text'}],
  smb: [
    {name: 'host', type: 'text', required: true},
    {name: 'share', type: 'text', required: true},
    {name: 'path', type: 'text'},
    {name: 'username', type: 'text', required: true},
  ],
  ftp: [
    {name: 'host', type: 'text', required: true},
    {name: 'port', type: 'number', default: 21},
    {name: 'username', type: 'text'},
    {name: 'path', type: 'text'},
    {name: 'tls', type: 'bool', default: false},
    {name: 'tls_verify', type: 'bool', default: true},
  ],
  sftp: [
    {name: 'host', type: 'text', required: true},
    {name: 'port', type: 'number', default: 22},
    {name: 'username', type: 'text', required: true},
    {name: 'path', type: 'text'},
  ],
  immich: [
    {name: 'url', type: 'text', required: true},
    {name: 'tls_verify', type: 'bool', default: true},
  ],
};

export const secretLabel = (kind: Kind): 'password' | 'apiKey' | null =>
  kind === 'folder' ? null : kind === 'immich' ? 'apiKey' : 'password';

export type Values = Record<string, string | boolean>;

export const initialValues = (kind: Kind): Values =>
  Object.fromEntries(fields[kind].map((f) => [f.name, f.type === 'bool' ? Boolean(f.default) : f.default === undefined ? '' : String(f.default)]));

/** Form values of a saved target. Only the form's own fields: a pinned SFTP host key is never
 * sent back, so an edit that keeps host and port keeps the pin. */
export const valuesFromConfig = (kind: Kind, config: Record<string, unknown>): Values =>
  Object.fromEntries(
    Object.entries(initialValues(kind)).map(([k, d]) => {
      const v = config[k];
      return [k, v === undefined || v === null ? d : typeof d === 'boolean' ? Boolean(v) : String(v)];
    }),
  );

/** Save body: secrets left blank are not sent, so the stored ones stay. */
export const targetBody = (name: string, config: object, secret: string, privateKey: string) => ({
  name: name.trim(),
  config,
  ...(secret ? {secret} : {}),
  ...(privateKey.trim() ? {private_key: privateKey} : {}),
});

/** Form values to the API's config object; null when a required field is empty. */
export function buildConfig(kind: Kind, values: Values): Record<string, string | number | boolean> | null {
  const config: Record<string, string | number | boolean> = {};
  for (const f of fields[kind]) {
    const v = values[f.name];
    if (f.type === 'bool') config[f.name] = Boolean(v);
    else if (String(v).trim() === '') {
      if (f.required) return null;
    } else config[f.name] = f.type === 'number' ? Number(v) : String(v).trim();
  }
  return config;
}

/** `GET /exports/summary`: how far a send is, with the first 200 failed photos, `held` first: videos that keep
 * something the user removed (`video_keeps_data`) and are sent only when the user says so for each. */
export type SendSummary = {
  queued: number;
  running: number;
  done: number;
  failed: number;
  held: number; // of the failed ones
  errors: {id: string; photo_id: string; attempts: number; error: string | null; remote_ref: string | null}[];
};

/** Photos still moving: the page keeps asking while this is true. */
export const inFlight = (s: SendSummary | undefined) => s !== undefined && s.queued + s.running > 0;

/** What the API lets go again: also a send whose worker died, with no photo marked failed. */
export const canRetry = (job: {status: string; error: string | null} | undefined) => job?.status === 'failed' && job.error !== 'cancelled';

/** "Retry failed" would send nothing: the API refuses it with `nothing_to_retry`. */
export const onlyHeld = (s: SendSummary) => s.held > 0 && s.failed === s.held && !inFlight(s);

/** Where the tab keeps the send that the Export page shows. */
export const JOB_KEY = 'export-job';

export const summary = (s: SendSummary) => ({done: s.done, failed: s.failed, total: s.queued + s.running + s.done + s.failed});
