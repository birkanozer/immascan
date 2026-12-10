import {useQuery} from '@tanstack/react-query';
import {api} from './api';
import type {Region, TileConfig} from './map-style';

export const useTileConfig = () => useQuery({queryKey: ['tileconfig'], queryFn: () => api<TileConfig>('/tiles/config')});
export const useRegions = () => useQuery({queryKey: ['regions'], queryFn: () => api<{items: Region[]}>('/tiles/regions')});
