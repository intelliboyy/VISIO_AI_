import type {
  AuthStatus,
  Camera,
  CameraStatusSnapshot,
  EventStats,
  SentinelEvent,
  Tokens,
  UploadInput,
  User,
} from './types'

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details: Record<string, unknown> = {},
  ) {
    super(message)
  }
}

export class AuthError extends Error {}

let base = ''
let tokens: Tokens | null = null
let onTokens: ((tokens: Tokens | null) => void) | null = null
let onUnauthorized: (() => void) | null = null
let refreshing: Promise<boolean> | null = null

export function configureApi(nextBase: string, nextTokens: Tokens | null): void {
  base = nextBase
  tokens = nextTokens
}

export function setTokenHandlers(
  persist: (tokens: Tokens | null) => void,
  unauthorized: () => void,
): void {
  onTokens = persist
  onUnauthorized = unauthorized
}

export function getBase(): string {
  return base
}

export function authHeaders(): Record<string, string> {
  return tokens?.access_token ? { Authorization: `Bearer ${tokens.access_token}` } : {}
}

/** Snapshot/clip URLs are absolute paths on the backend, not under /api/v1. */
export function absoluteUrl(path: string | null | undefined): string | null {
  if (!path) return null
  if (/^https?:\/\//i.test(path)) return path
  const origin = base.replace(/\/api\/v1\/?$/i, '')
  return `${origin}${path.startsWith('/') ? '' : '/'}${path}`
}

function timedFetch(url: string, init: RequestInit, timeoutMs: number): Promise<Response> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  return fetch(url, { ...init, signal: controller.signal }).finally(() => clearTimeout(timer))
}

async function readError(response: Response, fallback: string): Promise<ApiError> {
  const body = (await response.json().catch(() => null)) as
    | { error?: { code?: string; message?: string; details?: Record<string, unknown> } }
    | null
  return new ApiError(
    response.status,
    body?.error?.code ?? `HTTP_${response.status}`,
    body?.error?.message ?? `${fallback} (HTTP ${response.status})`,
    body?.error?.details ?? {},
  )
}

function networkError(error: unknown): Error {
  if (error instanceof ApiError || error instanceof AuthError) return error
  if (error instanceof Error && error.name === 'AbortError') {
    return new Error('The server did not answer in time. Check the address and Wi-Fi.')
  }
  return new Error('Cannot reach the Sentinel server. Check the address and network.')
}

async function doRefresh(): Promise<boolean> {
  if (!tokens?.refresh_token) return false
  refreshing ??= (async () => {
    try {
      const response = await timedFetch(`${base}/auth/mobile-refresh`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: tokens?.refresh_token }),
      }, 15000)
      if (!response.ok) return false
      const body = (await response.json()) as Tokens
      tokens = body
      onTokens?.(body)
      return true
    } catch {
      return false
    } finally {
      refreshing = null
    }
  })()
  return refreshing
}

async function request<T>(path: string, init: RequestInit = {}, timeoutMs = 20000, retry = true): Promise<T> {
  if (!base) throw new Error('Sentinel server is not configured')
  let response: Response
  try {
    response = await timedFetch(`${base}${path}`, {
      ...init,
      headers: { Accept: 'application/json', ...authHeaders(), ...(init.headers || {}) },
    }, timeoutMs)
  } catch (error) {
    throw networkError(error)
  }
  if (response.status === 401 && retry && !path.startsWith('/auth/')) {
    if (await doRefresh()) return request<T>(path, init, timeoutMs, false)
    onUnauthorized?.()
    throw new AuthError('Your session expired. Sign in again.')
  }
  if (!response.ok) throw await readError(response, 'Request failed')
  if (response.status === 204) return null as T
  return (await response.json()) as T
}

// ------------------------------------------------------------------ auth
export async function fetchAuthStatus(serverBase: string): Promise<AuthStatus> {
  const response = await timedFetch(`${serverBase}/auth/status`, { headers: { Accept: 'application/json' } }, 12000)
  if (!response.ok) throw await readError(response, 'Cannot reach the Sentinel server')
  return (await response.json()) as AuthStatus
}

export async function mobileLogin(username: string, password: string, deviceName: string): Promise<{ tokens: Tokens; user: User }> {
  const response = await timedFetch(`${base}/auth/mobile-login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify({ username, password, device_name: deviceName }),
  }, 20000)
  if (!response.ok) throw await readError(response, 'Sign-in failed')
  const body = (await response.json()) as Tokens & { user: User }
  const next: Tokens = {
    access_token: body.access_token,
    refresh_token: body.refresh_token,
    expires_in: body.expires_in,
    refresh_expires_in: body.refresh_expires_in,
  }
  tokens = next
  onTokens?.(next)
  return { tokens: next, user: body.user }
}

export function signOut(): void {
  tokens = null
  onTokens?.(null)
}

export const authApi = {
  me: () => request<User>('/auth/me'),
}

// ------------------------------------------------------------------ data
export const cameraApi = {
  list: async (): Promise<Camera[]> => {
    const body = await request<{ items: Camera[] }>('/cameras?limit=500')
    return body.items
  },
  statusSnapshot: (cameras: Camera[]): CameraStatusSnapshot[] => {
    const ts = new Date().toISOString()
    return cameras.map((camera) => ({
      camera_id: camera.id,
      name: camera.name,
      status: camera.status,
      ts,
    }))
  },
}

export const eventApi = {
  list: async (limit = 20): Promise<SentinelEvent[]> => {
    const body = await request<{ items: SentinelEvent[] }>(`/events?limit=${limit}`)
    return body.items
  },
  stats: (range = '24h') => request<EventStats>(`/events/stats?range=${range}`),
  acknowledge: (id: string) =>
    request<SentinelEvent>(`/events/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status: 'acknowledged' }),
    }),
  upload: (input: UploadInput) => {
    const form = new FormData()
    form.append('photo', {
      uri: input.photoUri,
      name: `field-${Date.now()}.jpg`,
      type: 'image/jpeg',
    } as unknown as Blob)
    form.append('camera_id', input.cameraId)
    form.append('type', 'manual_event')
    form.append('severity', input.severity)
    form.append('note', input.note)
    form.append('captured_at', input.capturedAt)
    form.append('camera_status', JSON.stringify(input.cameraStatus))
    form.append('device', input.device)
    if (input.latitude !== undefined) form.append('latitude', String(input.latitude))
    if (input.longitude !== undefined) form.append('longitude', String(input.longitude))
    return request<SentinelEvent>('/events', { method: 'POST', body: form }, 60000, false)
  },
}

export function errorMessage(error: unknown): string {
  if (error instanceof Error) return error.message
  return 'Something went wrong'
}
