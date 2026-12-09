'use client';
import {useQueryClient} from '@tanstack/react-query';
import {useTranslations} from 'next-intl';
import {PasswordForm} from '@/components/password-form';
import {useRouter} from '@/i18n/navigation';
import {api} from '@/lib/api';

export default function Login() {
  const t = useTranslations('login');
  const router = useRouter();
  const qc = useQueryClient();
  return (
    <PasswordForm
      title={t('title')}
      submit={t('submit')}
      autoComplete="current-password"
      onSubmit={async (password) => {
        await api('/login', 'POST', {password});
        qc.clear();
        router.replace('/scan');
      }}
    />
  );
}
