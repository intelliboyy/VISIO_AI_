// Evidence clip + retention settings (backend: app/evidence.py, GET/PUT /api/v1/settings/evidence).
import { apiFetch, readApiError } from '@/lib/services/auth'
import { API_BASE } from '@/lib/services/base'

export interface EvidenceSettings { clip_s: number; clips_days: number; events_days: number; min_free_gb: number }
export interface EvidenceStatus {
  recording_paths: string[]; disk_low: boolean; free_gb: number; settings: EvidenceSettings
  last_retention: { at?: string; events_removed?: number; clips_removed?: number }
}

export const evidenceService = {
  async get(): Promise<EvidenceStatus> {
    const r = await apiFetch(`${API_BASE}/settings/evidence`, { cache: 'no-store' })
    if (!r.ok) throw await readApiError(r, 'evidence settings')
    return r.json()
  },
  async save(patch: Partial<EvidenceSettings>): Promise<EvidenceStatus> {
    const r = await apiFetch(`${API_BASE}/settings/evidence`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch) })
    if (!r.ok) throw await readApiError(r, 'saving evidence settings')
    return r.json()
  },
}

// Site time zone (backend: app/api_events.py, GET/PUT /api/v1/settings/site). timezone null → the PC's own zone.
export interface SiteSettings { timezone: string; tz_abbr: string; utc_offset: string; source: 'setting' | 'system'; system_timezone: string }
export const siteService = {
  async get(): Promise<SiteSettings> {
    const r = await apiFetch(`${API_BASE}/settings/site`, { cache: 'no-store' })
    if (!r.ok) throw await readApiError(r, 'site time zone')
    return r.json()
  },
  async save(timezone: string | null): Promise<SiteSettings> {
    const r = await apiFetch(`${API_BASE}/settings/site`, { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ timezone }) })
    if (!r.ok) throw await readApiError(r, 'saving site time zone')
    return r.json()
  },
}
