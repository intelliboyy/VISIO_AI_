// Admin profile (first-run): the admin's name (user menu, top right) and the organization (header, replaces any demo
// company name). Stored on the server (GET/PUT /api/v1/profile) so every browser shows the same names.
import { useQuery } from '@tanstack/react-query'
import { create } from 'zustand'
import { USE_MOCK } from '@/lib/mock/cameras'
import { API_BASE } from '@/lib/services/system'
import { apiFetch, ROLE_LABEL, useSession } from '@/lib/services/auth'

export interface Profile { configured: boolean; admin_name: string | null; organization: string | null }

export const profileService = {
  async get(): Promise<Profile> {
    const r = await apiFetch(`${API_BASE}/profile`, { cache: 'no-store' })
    if (!r.ok) throw new Error(`profile: HTTP ${r.status}`)
    return r.json()
  },
  async save(admin_name: string, organization: string): Promise<Profile> {
    const r = await apiFetch(`${API_BASE}/profile`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ admin_name, organization }) })
    const body = await r.json().catch(() => null)
    if (!r.ok) throw new Error(body?.error?.message ?? `profile: HTTP ${r.status}`)
    return body as Profile
  },
}

/** "Alex Morgan" → "AM"; "acme" → "A"; empty → "?". */
export function initials(name: string | null | undefined): string {
  const parts = (name ?? '').trim().split(/\s+/).filter(Boolean)
  if (!parts.length) return '?'
  return (parts.length === 1 ? parts[0][0] : parts[0][0] + parts[parts.length - 1][0]).toUpperCase()
}

/** Trim and collapse spaces; valid when 1–60 characters (same rule as the backend). */
export function cleanName(value: string): { value: string; valid: boolean } {
  const v = value.split(/\s+/).filter(Boolean).join(' ')
  return { value: v, valid: v.length >= 1 && v.length <= 60 }
}

export const PROFILE_KEY = ['profile']

/** Display names with safe fallbacks (mock mode / not configured yet / backend down). */
export function useProfile() {
  const q = useQuery({ queryKey: PROFILE_KEY, queryFn: profileService.get, enabled: !USE_MOCK, staleTime: 5 * 60_000, retry: 1 })
  const me = useSession((s) => s.me)                       // signed-in user's own name (several users per system)
  const name = me?.name ?? q.data?.admin_name ?? (USE_MOCK ? 'Jordan Davis' : 'Administrator')
  const organization = q.data?.organization ?? (USE_MOCK ? 'Northstar Manufacturing' : 'Your organization')
  const roleLabel = me ? ROLE_LABEL[me.role] : 'Administrator'
  return { ...q, name, organization, roleLabel, initials: initials(name), orgInitial: initials(organization).slice(0, 1) }
}

/** Open the profile dialog from anywhere (user menu). */
export const useProfileDialog = create<{ open: boolean; setOpen: (open: boolean) => void }>((set) => ({ open: false, setOpen: (open) => set({ open }) }))
