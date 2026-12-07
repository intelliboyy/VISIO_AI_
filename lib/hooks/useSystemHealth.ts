'use client'

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { usePathname } from 'next/navigation'
import { normalizePath } from '@/lib/navigation'
import { getSystemHealth, selectGpu } from '@/lib/services/system'

/** Pages whose content is the live metrics; elsewhere only the shell's small indicators need them. */
const LIVE_PAGES = new Set(['/', '/system'])
export const healthInterval = (path: string) => (LIVE_PAGES.has(normalizePath(path)) ? 2000 : 5000)

/** Shared poll of host metrics (2 s on the dashboard and System health, 5 s elsewhere); every widget using it shares one request. */
export function useSystemHealth() {
  const every = healthInterval(usePathname() ?? '/')
  return useQuery({
    queryKey: ['system', 'health'],
    queryFn: ({ signal }) => getSystemHealth(signal),
    refetchInterval: every,
    refetchIntervalInBackground: false,
    retry: false,
    staleTime: 1500,
  })
}

/** GPU picker: persists the choice on the backend, then refreshes health so every widget switches at once. */
export function useSelectGpu() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: selectGpu,
    onSuccess: () => client.invalidateQueries({ queryKey: ['system', 'health'] }),
  })
}
