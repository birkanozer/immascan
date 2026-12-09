'use client';
import {useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {PasswordForm} from '@/components/password-form';
import {useRouter} from '@/i18n/navigation';
import {api} from '@/lib/api';

export default function Setup() {
  const t = useTranslations('setup');
  const router = useRouter();
  const qc = useQueryClient();
  return (
    <PasswordForm
      title={t('title')}
      intro={t('intro')}
      hint={t('hint')}
      submit={t('submit')}
      autoComplete="new-password"
      validate={(p) => (p.length < 8 ? 'password_too_short' : null)}
      onSubmit={async (password) => {
        await api('/setup', 'POST', {password});
        await api('/login', 'POST', {password});
        qc.clear();
        router.replace('/scan');
      }}
    />
  );
}
