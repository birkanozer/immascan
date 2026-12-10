'use client';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {Button} from 'primereact/button';
import {ConfirmDialog, confirmDialog} from 'primereact/confirmdialog';
import {InputText} from 'primereact/inputtext';
import {useState} from 'react';
import {api} from '@/lib/api';
import {errorCode, errorKey} from '@/lib/errors';
import {buildConfig, clearText, defaultKind, fields, initialValues, Kind, kinds, secretLabel, Values} from '@/lib/export';

export type Target = {
  id: string;
  kind: Kind;
  name: string;
  config: Record<string, string | number | boolean | null>;
  has_secret: boolean;
};

export const useTargets = () => useQuery({queryKey: ['targets'], queryFn: () => api<Target[]>('/targets')});

type TestResult = {ok: boolean; error: string | null; host_key: string | null};

function TargetRow({target}: {target: Target}) {
  const t = useTranslations();
  const qc = useQueryClient();
  const test = useMutation({
    mutationFn: () => api<TestResult>(`/targets/${target.id}/test`, 'POST'),
    onSettled: () => qc.invalidateQueries({queryKey: ['targets']}), // a first SFTP test pins the host key
  });
  const del = useMutation({
    mutationFn: () => api(`/targets/${target.id}`, 'DELETE'),
    onSuccess: () => qc.invalidateQueries({queryKey: ['targets']}),
  });
  const hostKey = target.config.host_key;
  const failure = test.isError ? errorCode(test.error) : test.data && !test.data.ok ? test.data.error : null;
  return (
    <li>
      <strong>{target.name}</strong> ({t(`export.kinds.${target.kind}`)}){' '}
      {target.has_secret && <small>{t('export.secretStored')}. </small>}
      {typeof hostKey === 'string' && (
        <small>
          {t('export.fingerprint')}: <code>{hostKey}</code>{' '}
        </small>
      )}
      <Button
        type="button"
        size="small"
        outlined
        label={t('export.test')}
        aria-label={`${t('export.test')}: ${target.name}`}
        loading={test.isPending}
        onClick={() => test.mutate()}
      />{' '}
      <Button
        type="button"
        size="small"
        severity="danger"
        text
        label={t('export.delete')}
        aria-label={`${t('export.delete')}: ${target.name}`}
        onClick={() =>
          confirmDialog({
            group: 'targets',
            message: t('export.deleteConfirm', {name: target.name}),
            acceptLabel: t('app.confirm'),
            rejectLabel: t('app.cancel'),
            accept: () => del.mutate(),
          })
        }
      />
      {test.data?.ok && <span role="status"> {t('export.testOk')}</span>}
      {(failure || del.isError) && <span role="alert"> {t(errorKey(failure ?? errorCode(del.error)))}</span>}
    </li>
  );
}

function AddTarget() {
  const t = useTranslations();
  const qc = useQueryClient();
  const [kind, setKind] = useState<Kind>(defaultKind);
  const [name, setName] = useState('');
  const [values, setValues] = useState<Values>(initialValues(defaultKind));
  const [secret, setSecret] = useState('');
  const [invalid, setInvalid] = useState(false);
  const label = secretLabel(kind);
  const create = useMutation({
    mutationFn: (body: object) => api('/targets', 'POST', body),
    onSuccess: () => {
      setName('');
      setSecret('');
      setValues(initialValues(kind));
      qc.invalidateQueries({queryKey: ['targets']});
    },
  });

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const config = buildConfig(kind, values);
    setInvalid(!config || !name.trim());
    if (config && name.trim()) create.mutate({kind, name: name.trim(), config, secret: secret || undefined});
  }

  return (
    <form onSubmit={submit} aria-label={t('export.add')}>
      <h3>{t('export.add')}</h3>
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
      <label>
        {t('export.name')}
        <InputText required aria-required value={name} onChange={(e) => setName(e.target.value)} />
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
            <InputText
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
      {label && (
        <label>
          {t(`export.${label}`)}
          <InputText type="password" autoComplete="off" value={secret} onChange={(e) => setSecret(e.target.value)} />
          <small>{t('export.secretHint')}</small>
        </label>
      )}
      {kind === 'immich' && <p>{t('export.immichHint')}</p>}
      {(invalid || create.isError) && <p role="alert">{t(errorKey(invalid ? 'invalid_config' : errorCode(create.error)))}</p>}
      <Button type="submit" label={t('export.save')} loading={create.isPending} />
    </form>
  );
}

export function ExportTargets() {
  const t = useTranslations();
  const targets = useTargets();
  return (
    <section>
      <ConfirmDialog group="targets" />
      <h2>{t('export.targets')}</h2>
      {targets.data?.length === 0 && <p>{t('export.noTargets')}</p>}
      <ul>
        {targets.data?.map((x) => (
          <TargetRow key={x.id} target={x} />
        ))}
      </ul>
      <AddTarget />
    </section>
  );
}
