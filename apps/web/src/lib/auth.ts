import {useQuery} from '@tanstack/react-query';
import {api} from './api';

export const useSetup = () =>
  useQuery({queryKey: ['setup'], queryFn: () => api<{password_set: boolean}>('/setup')});

export const useSession = (enabled: boolean) =>
  useQuery({queryKey: ['session'], queryFn: () => api<{authenticated: boolean}>('/session'), enabled});
