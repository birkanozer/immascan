'use client';
import {useTranslations} from 'next-intl';
import {Button} from 'primereact/button';
import {InputText} from 'primereact/inputtext';
import {useId, useState} from 'react';
import {errorCode, errorKey} from '@/lib/errors';

type Props = {
  title: string;
  intro?: string;
  hint?: string;
  submit: string;
  autoComplete: 'new-password' | 'current-password';
  onSubmit: (password: string) => Promise<void>;
  /** client-side check; returns an error code */
  validate?: (password: string) => string | null;
};

export function PasswordForm({title, intro, hint, submit, autoComplete, onSubmit, validate}: Props) {
  const t = useTranslations();
  const id = useId();
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(e: React.FormEvent) {
    e.preventDefault();
    const invalid = validate?.(password) ?? null;
    if (invalid) return setError(invalid);
    setBusy(true);
    setError(null);
    try {
      await onSubmit(password);
    } catch (err) {
      setError(errorCode(err));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={run}>
      <h1>{title}</h1>
      {intro && <p>{intro}</p>}
      <label htmlFor={id}>{t('setup.password')}</label>
      <InputText
        id={id}
        type="password"
        value={password}
        onChange={(e) => setPassword(e.target.value)}
        autoComplete={autoComplete}
        autoFocus
        required
        aria-describedby={hint ? `${id}-hint` : undefined}
        aria-invalid={error ? true : undefined}
      />
      {hint && <small id={`${id}-hint`}>{hint}</small>}
      {error && (
        <div role="alert" className="error">
          {t(errorKey(error))}
        </div>
      )}
      <Button type="submit" disabled={busy}>
        {submit}
      </Button>
    </form>
  );
}
