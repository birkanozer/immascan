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

export type ExportRow = {id: string; photo_id: string; status: string};

/** Rows still moving: the progress list keeps polling while this is true. */
export const inFlight = (rows: ExportRow[]) => rows.some((r) => r.status === 'queued' || r.status === 'running');

export const summary = (rows: ExportRow[]) => ({
  done: rows.filter((r) => r.status === 'done').length,
  failed: rows.filter((r) => r.status === 'failed').length,
  total: rows.length,
});
