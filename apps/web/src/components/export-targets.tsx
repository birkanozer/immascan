'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {useState} from 'react';
import {useConfirm} from '@/components/confirm';
import {Err} from '@/components/err';
import {api} from '@/lib/api';
import {errorKey} from '@/lib/errors';
import {
  buildConfig,
  clearText,
  defaultKind,
  fields,
  initialValues,
  Kind,
  kinds,
  secretLabel,
  targetBody,
  Values,
  valuesFromConfig,
} from '@/lib/export';

export type Target = {
  id: string;
  kind: Kind;
  name: string;
  config: Record<string, string | number | boolean | null>;
  has_secret: boolean;
  has_key: boolean;
  provisioned: boolean; // declared in the compose file: read-only here
};

export const useTargets = () => useQuery({queryKey: ['targets'], queryFn: () => api<Target[]>('/targets')});

type TestResult = {ok: boolean; error: string | null; host_key: string | null};

/** Folder targets write below /export; says so when it is not mounted or not writable. */
function FolderRootHint() {
  const t = useTranslations();
  const root = useQuery({queryKey: ['folder-root'], queryFn: () => api<TestResult>('/targets/folder-root')});
  return root.data && !root.data.ok ? <p role="note">{t(errorKey(root.data.error))}</p> : null;
}

function TargetRow({target}: {target: Target}) {
  const t = useTranslations();
  const confirm = useConfirm();
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const test = useMutation({
    mutationFn: () => api<TestResult>(`/targets/${target.id}/test`, 'POST'),
    onSettled: () => qc.invalidateQueries({queryKey: ['targets']}), // a first SFTP test pins the host key
  });
  const del = useMutation({
    mutationFn: () => api(`/targets/${target.id}`, 'DELETE'),
    onSuccess: () => qc.invalidateQueries({queryKey: ['targets']}),
  });
  const hostKey = target.config.host_key;
  const failure = test.error ?? (test.data && !test.data.ok ? (test.data.error ?? 'unknown') : null);
  return (
    <li>
      {confirm.dialog}
      <strong>{target.name}</strong> ({t(`export.kinds.${target.kind}`)}){' '}
      {target.has_secret && <small>{t('export.secretStored')}. </small>}
      {target.has_key && <small>{t('export.keyStored')}. </small>}
      {target.provisioned && <small>{t('export.provisioned')}. </small>}
      {typeof hostKey === 'string' && (
        <small>
          {t('export.fingerprint')}: <code>{hostKey}</code>{' '}
        </small>
      )}
      <button
        type="button"
        className="btn btn-sm"
        aria-label={`${t('export.test')}: ${target.name}`}
        disabled={test.isPending}
        onClick={() => test.mutate()}
      >
        {t('export.test')}
      </button>{' '}
      {test.isPending && <progress aria-label={t('export.test')} />}{' '}
      {!target.provisioned && (
        <>
          <button
            type="button"
            className="btn btn-sm"
            aria-label={`${t('export.edit')}: ${target.name}`}
            aria-expanded={editing}
            onClick={() => setEditing(!editing)}
          >
            {t('export.edit')}
          </button>{' '}
          <button
            type="button"
            className="btn btn-sm danger"
            aria-label={`${t('export.delete')}: ${target.name}`}
            onClick={() => confirm.ask(t('export.deleteConfirm', {name: target.name}), () => del.mutate())}
          >
            {t('export.delete')}
          </button>
        </>
      )}
      {test.data?.ok && <span role="status"> {t('export.testOk')}</span>}
      <Err error={failure ?? del.error} />
      {target.kind === 'folder' && <FolderRootHint />}
      {editing && <TargetForm target={target} onDone={() => setEditing(false)} />}
    </li>
  );
}

/** Adds a target, or edits `target` (its kind stays; secrets left blank stay as stored). */
function TargetForm({target, onDone}: {target?: Target; onDone?: () => void}) {
  const t = useTranslations();
  const qc = useQueryClient();
  const [kind, setKind] = useState<Kind>(target?.kind ?? defaultKind);
  const [name, setName] = useState(target?.name ?? '');
  const [values, setValues] = useState<Values>(target ? valuesFromConfig(target.kind, target.config) : initialValues(defaultKind));
  const [secret, setSecret] = useState('');
  const [privateKey, setPrivateKey] = useState('');
  const [invalid, setInvalid] = useState(false);
  const label = secretLabel(kind);
  const title = t(target ? 'export.editTitle' : 'export.add');
  const save = useMutation({
    mutationFn: (body: object) => (target ? api(`/targets/${target.id}`, 'PATCH', body) : api('/targets', 'POST', {kind, ...body})),
    onSuccess: () => {
      setSecret('');
      setPrivateKey('');
      if (!target) {
        setName('');
        setValues(initialValues(kind));
      }
      qc.invalidateQueries({queryKey: ['targets']});
      onDone?.();
    },
  });

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const config = buildConfig(kind, values);
    setInvalid(!config || !name.trim());
    if (config && name.trim()) save.mutate(targetBody(name, config, secret, privateKey));
  }

  return (
    <form onSubmit={submit} aria-label={target ? `${title}: ${target.name}` : title}>
      <h3>{title}</h3>
      {!target && (
        <label>
          {t('export.kind')}
          <select
            value={kind}
            onChange={(e) => {
              setKind(e.target.value as Kind);
              setValues(initialValues(e.target.value as Kind));
            }}
          >
            {kinds.map((k) => (
              <option key={k} value={k}>
                {t(`export.kinds.${k}`)}
              </option>
            ))}
          </select>
        </label>
      )}
      <label>
        {t('export.name')}
        <input required aria-required value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      {fields[kind].map((f) =>
        f.type === 'bool' ? (
          <label key={f.name}>
            <span>
              <input
                type="checkbox"
                checked={Boolean(values[f.name])}
                onChange={(e) => setValues({...values, [f.name]: e.target.checked})}
              />{' '}
              {t(`export.fields.${f.name}`)}
            </span>
          </label>
        ) : (
          <label key={f.name}>
            {t(`export.fields.${f.name}`)}
            <input
              required={f.required}
              aria-required={f.required}
              type={f.type === 'number' ? 'number' : 'text'}
              value={String(values[f.name])}
              onChange={(e) => setValues({...values, [f.name]: e.target.value})}
            />
          </label>
        ),
      )}
      {clearText(kind, values) && <p role="note">{t('export.ftpClear')}</p>}
      {kind === 'folder' && <small>{t('export.folderHint')}</small>}
      {kind === 'folder' && !target && <FolderRootHint />}
      {label && (
        <label>
          {t(`export.${label}`)}
          <input type="password" autoComplete="off" value={secret} onChange={(e) => setSecret(e.target.value)} />
          <small>{t(target?.has_secret ? 'export.secretKeep' : 'export.secretHint')}</small>
        </label>
      )}
      {kind === 'sftp' && (
        <label>
          {t('export.privateKey')}
          <textarea
            rows={4}
            autoComplete="off"
            spellCheck={false}
            value={privateKey}
            onChange={(e) => setPrivateKey(e.target.value)}
          />
          <small>
            {target?.has_key && `${t('export.secretKeep')} `}
            {t('export.privateKeyHint')}
          </small>
        </label>
      )}
      {kind === 'immich' && <p>{t('export.immichHint')}</p>}
      <Err error={invalid ? 'invalid_config' : save.error} />
      <div className="row">
        <button type="submit" className="btn primary" disabled={save.isPending}>
          {t('export.save')}
        </button>
        {target && (
          <button type="button" className="btn" onClick={onDone}>
            {t('app.cancel')}
          </button>
        )}
      </div>
    </form>
  );
}

export function ExportTargets() {
  const t = useTranslations();
  const targets = useTargets();
  return (
    <section>
      <h2>{t('export.targets')}</h2>
      {targets.data?.length === 0 && <p>{t('export.noTargets')}</p>}
      <ul>
        {targets.data?.map((x) => (
          <TargetRow key={x.id} target={x} />
        ))}
      </ul>
      <TargetForm />
    </section>
  );
}
