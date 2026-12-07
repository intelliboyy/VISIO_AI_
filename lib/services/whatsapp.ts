// WhatsApp alerts to owner numbers (backend: app/api_whatsapp.py). Admin only. The API key never reaches the browser.
import { apiFetch, readApiError } from '@/lib/services/auth'
import { API_BASE } from '@/lib/services/base'

export interface WhatsAppRecipient { phone: string; name: string; consent_at: string; consent_by: string | null }
export interface WhatsAppEventType { id: string; label: string; group: string }
export interface WhatsAppSettings {
  enabled: boolean; recipients: WhatsAppRecipient[]; event_types: string[]
  configured: boolean; problem: string | null; business_number: string | null; account: string | null
  /** Whether an API key is saved (the key itself is never sent to the browser) and where it comes from. */
  api_key_set: boolean; key_source: 'settings' | 'server' | null; base_url: string
  available_types: WhatsAppEventType[]
}
/** New numbers carry `consent: true` (the owner agreed); saved ones keep their recorded consent. */
export interface WhatsAppRecipientInput { phone: string; name: string; consent?: boolean }
/** `api_key`: undefined/null = keep the saved key, '' = remove it, otherwise replace it. */
export interface WhatsAppSettingsInput {
  enabled: boolean; recipients: WhatsAppRecipientInput[]; event_types: string[]
  api_key?: string | null; business_number?: string; base_url?: string
}
export interface WhatsAppStatus { phone: string; window_open: boolean | null; last_inbound_at: string | null; consent: 'ok' | 'no_consent' | 'opted_out'; error: string | null }
export interface WhatsAppTestResult { ok: boolean; window_open: boolean | null; message_id: string | null; error: string | null }
export interface WhatsAppDelivery {
  event_id: string; phone: string; camera_id: string; event_type: string; route: 'media' | 'text' | 'template' | 'template_fallback' | null
  status: 'pending' | 'sent' | 'failed' | 'skipped' | 'fallback_queued' | 'retry_queued'; message_id: string | null; meta_error_code: number | null
  error: string | null; created_at: string; updated_at: string
}

export const MAX_RECIPIENTS = 5
const WINDOW_MS = 24 * 3600 * 1000

/** Same rule as the backend (app/whatsapp/vms.py parse_phone): digits with country code; a 10-digit Indian mobile gets 91. */
export function normalizeOwnerPhone(raw: string): string | null {
  let text = raw.replace(/[\s\-().]/g, '')
  if (/^[6-9]\d{9}$/.test(text)) text = `91${text}`
  else if (/^0[6-9]\d{9}$/.test(text)) text = `91${text.slice(1)}`
  else if (text.startsWith('+')) text = text.slice(1)
  else if (text.startsWith('00')) text = text.slice(2)
  return /^[1-9]\d{7,14}$/.test(text) ? text : null
}

/** '919811122233' → '+91 98111 22233' (Indian numbers grouped, others as +<digits>). */
export function formatPhone(digits: string): string {
  return /^91\d{10}$/.test(digits) ? `+91 ${digits.slice(2, 7)} ${digits.slice(7)}` : `+${digits}`
}

/** When the free 24-hour window ends, or null when it is closed / unknown. */
export function windowEndsAt(lastInboundAt: string | null, now = Date.now()): Date | null {
  if (!lastInboundAt) return null
  const end = new Date(lastInboundAt).getTime() + WINDOW_MS
  return Number.isFinite(end) && end > now ? new Date(end) : null
}

async function call<T>(path: string, what: string, init: RequestInit = {}): Promise<T> {
  const r = await apiFetch(`${API_BASE}${path}`, { cache: 'no-store', ...init })
  if (!r.ok) throw await readApiError(r, what)
  return r.json()
}
const body = (data: unknown): RequestInit => ({ headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) })

export const whatsappService = {
  get: () => call<WhatsAppSettings>('/settings/whatsapp', 'WhatsApp settings'),
  save: (input: WhatsAppSettingsInput) => call<WhatsAppSettings>('/settings/whatsapp', 'saving WhatsApp settings', { method: 'PUT', ...body(input) }),
  test: (phone: string) => call<WhatsAppTestResult>('/settings/whatsapp/test', 'sending the WhatsApp test', { method: 'POST', ...body({ phone }) }),
  status: () => call<{ items: WhatsAppStatus[] }>('/settings/whatsapp/status', 'WhatsApp status').then((r) => r.items),
  deliveries: (limit = 20) => call<{ items: WhatsAppDelivery[] }>(`/notifications/whatsapp?limit=${limit}`, 'recent WhatsApp alerts').then((r) => r.items),
}
