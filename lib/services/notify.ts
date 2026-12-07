// E-mail notifications (backend: app/api_notify.py). Admin only.
import { apiFetch, readApiError } from '@/lib/services/auth'
import { API_BASE } from '@/lib/services/base'

export type SmtpSecurity = 'starttls' | 'ssl' | 'none'
export const SECURITY_LABEL: Record<SmtpSecurity, string> = { starttls: 'STARTTLS (usually port 587)', ssl: 'SSL/TLS (usually port 465)', none: 'None (unencrypted)' }
export const DEFAULT_PORT: Record<SmtpSecurity, number> = { starttls: 587, ssl: 465, none: 25 }
export interface NotifySettings {
  enabled: boolean; host: string; port: number; security: SmtpSecurity; username: string; password_set: boolean
  from_address: string; from_name: string; public_url: string; attach_snapshot: boolean
}
/** `password`: undefined/null = keep, '' = clear. */
export type NotifySettingsInput = Omit<NotifySettings, 'password_set'> & { password?: string | null }
export type OutboxStatus = 'pending' | 'sent' | 'failed' | 'skipped'
export interface OutboxItem {
  id: number; created_at: string | null; event_id: string | null; department_id: string; recipients: string[]; subject: string
  status: OutboxStatus; attempts: number; next_try_at: string | null; last_error: string | null; sent_at: string | null; kind: 'single' | 'digest'
}

async function call<T>(path: string, what: string, init: RequestInit = {}): Promise<T> {
  const r = await apiFetch(`${API_BASE}${path}`, { cache: 'no-store', ...init })
  if (!r.ok) throw await readApiError(r, what)
  return r.json()
}
const body = (data: unknown): RequestInit => ({ headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) })

export const notifyService = {
  get: () => call<NotifySettings>('/settings/notifications', 'notification settings'),
  save: (input: NotifySettingsInput) => call<NotifySettings>('/settings/notifications', 'saving notification settings', { method: 'PUT', ...body(input) }),
  test: (to: string) => call<{ ok: boolean; error: string | null }>('/settings/notifications/test', 'sending the test e-mail', { method: 'POST', ...body({ to }) }),
  outbox: (limit = 20) => call<{ items: OutboxItem[] }>(`/notifications/outbox?limit=${limit}`, 'recent deliveries').then((r) => r.items),
}
