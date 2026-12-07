// Remote access for the phone app (backend: app/api_remote.py). Admin only. The tunnel token never reaches the browser.
import { apiFetch, readApiError } from '@/lib/services/auth'
import { API_BASE } from '@/lib/services/base'

export interface RemoteAccessSettings {
  enabled: boolean
  /** auto: a free quick tunnel, nothing to set up. token: the site's own Cloudflare tunnel and address. */
  mode: 'auto' | 'token'
  /** The site's own address (token mode). */
  public_url: string
  /** Where phones reach this PC right now ('' while unknown). */
  current_url: string
  /** Whether a tunnel token is saved (the token itself is never sent back). */
  token_set: boolean
  /** The service address to enter for the tunnel's public hostname in the Cloudflare dashboard. */
  local_service: string
  state: 'off' | 'error' | 'connecting' | 'connected'; problem: string | null
}
/** `token`: undefined = keep the saved one, '' = remove it, otherwise replace it. */
export interface RemoteAccessInput { enabled: boolean; mode?: 'auto' | 'token'; public_url?: string; token?: string }
/** What a phone scans. `ready` is false while the connection is still being set up. */
export interface PhonePairing {
  ready: boolean; code: string | null; qr: string | null; url: string
  state: RemoteAccessSettings['state']; problem: string | null
}

/** '' stays '', 'client1.example.com' → 'https://client1.example.com'; null when it is not a usable tunnel address. */
export function normalizeTunnelUrl(raw: string): string | null {
  const text = raw.trim().replace(/\/+$/, '')
  if (!text) return ''
  const url = text.includes('://') ? text : `https://${text}`
  return /^https:\/\/[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(:\d+)?$/.test(url) ? url : null
}

async function call<T = RemoteAccessSettings>(what: string, init: RequestInit = {}, path = '/settings/remote-access'): Promise<T> {
  const r = await apiFetch(`${API_BASE}${path}`, { cache: 'no-store', ...init })
  if (!r.ok) throw await readApiError(r, what)
  return r.json()
}

export const remoteService = {
  get: () => call('remote access settings'),
  save: (input: RemoteAccessInput) => call('saving remote access settings',
    { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(input) }),
  /** Switches remote access on (nothing else to configure) and returns the QR code once it is ready. */
  connectPhone: () => call<PhonePairing>('connecting a phone', { method: 'POST' }, '/remote/pairing'),
  pairing: () => call<PhonePairing>('phone connection', {}, '/remote/pairing'),
}
