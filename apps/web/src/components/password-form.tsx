'use client';
import {useTranslations} from 'next-intl';
import {useId, useState} from 'react';
import {Err} from '@/components/err';
import {errorCode} from '@/lib/errors';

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
      <input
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
      <Err error={error} />
      <button type="submit" className="btn primary" disabled={busy}>
        {submit}
      </button>
    </form>
  );
}
