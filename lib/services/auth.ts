// Sign-in, users and audit log (backend: app/api_auth.py, app/security/).
// The session lives in HttpOnly cookies set by the backend, so every same-origin request (fetch, <img>, WebSocket)
// is authenticated without handling tokens here. apiFetch() refreshes an expired session once and otherwise
// announces 'vms:auth-required' (the AuthGate then shows the sign-in screen).
import { create } from 'zustand'
import { API_BASE } from '@/lib/services/base'

export type Role = 'viewer' | 'operator' | 'admin'
export const ROLES: Role[] = ['viewer', 'operator', 'admin']
export const ROLE_LABEL: Record<Role, string> = { viewer: 'Viewer', operator: 'Operator', admin: 'Administrator' }
export const ROLE_HELP: Record<Role, string> = {
  viewer: 'Watch cameras, events and analytics',
  operator: 'Viewer + run analyses and acknowledge events',
  admin: 'Everything: cameras, users, settings',
}

export type Severity = 'info' | 'low' | 'medium' | 'high' | 'critical'
export const SEVERITY_ORDER: Severity[] = ['info', 'low', 'medium', 'high', 'critical']
export interface Me {
  username: string; name: string; role: Role; enabled: boolean; created_at: number; last_login_at: number | null
  department?: string | null                 // department id (decides which events a non-admin receives)
  department_name?: string | null            // /auth/me only
  allowed_event_types?: string[] | null      // /auth/me only; null = every type (administrator)
  severity_floor?: Severity | null           // /auth/me only
}
export interface Department { id: string; name: string; event_types: string[]; severity_floor: Severity | null; created_at: number; emails: string[]; email_enabled: boolean }
export interface EventTypeInfo { id: string; label: string; group: string }
/** Demo edition trial licence (backend app/licensing). `enabled: false` in the standard edition. */
export interface LicenseStatus {
  enabled: boolean; edition: string; state: 'standard' | 'unactivated' | 'active' | 'locked'
  site: string | null; expires_at: number | null; seconds_left: number; reason: string | null
}
export interface AuthStatus { auth_enabled: boolean; setup_required: boolean; setup_allowed_here: boolean; user: Me | null; license?: LicenseStatus }
export interface AuditEntry { ts: number; action: string; actor: string; role: Role | null; target: string | null; outcome: string; ip: string | null }

/** Same role ranking as the backend (viewer < operator < admin). */
export function hasRole(me: Pick<Me, 'role'> | null | undefined, need: Role): boolean {
  return !!me && ROLES.indexOf(me.role) >= ROLES.indexOf(need)
}

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public fields: Record<string, string> = {}) { super(message) }
}

export async function readApiError(r: Response, fallback: string): Promise<ApiError> {
  const body = (await r.json().catch(() => null)) as { error?: { code?: string; message?: string; details?: { fields?: Record<string, string> } } } | null
  return new ApiError(r.status, body?.error?.code ?? `HTTP_${r.status}`, body?.error?.message ?? `${fallback} (HTTP ${r.status})`, body?.error?.details?.fields ?? {})
}

// ------------------------------------------------------------------ fetch with session refresh
let refreshing: Promise<boolean> | null = null

/** One refresh at a time, shared by every request that hit 401 meanwhile. */
export function refreshSession(): Promise<boolean> {
  refreshing ??= fetch(`${API_BASE}/auth/refresh`, { method: 'POST', cache: 'no-store' })
    .then((r) => r.ok)
    .catch(() => false)
    .finally(() => { refreshing = null })
  return refreshing
}

export const AUTH_REQUIRED_EVENT = 'vms:auth-required'
export const LICENSE_LOCKED_EVENT = 'vms:license-locked'      // Demo edition: the trial ended while the app was open

export async function apiFetch(input: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(input, init)
  if (response.status === 403 && typeof window !== 'undefined') {
    const body = (await response.clone().json().catch(() => null)) as { error?: { code?: string } } | null
    if (body?.error?.code === 'LICENSE_LOCKED') window.dispatchEvent(new CustomEvent(LICENSE_LOCKED_EVENT))
  }
  if (response.status !== 401 || input.startsWith(`${API_BASE}/auth/`)) return response
  if (await refreshSession()) return fetch(input, init)
  if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent(AUTH_REQUIRED_EVENT))
  return response
}

const json = (body: unknown): RequestInit => ({ headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })

async function call<T>(path: string, init: RequestInit = {}, fallback = 'request failed'): Promise<T> {
  const r = await apiFetch(`${API_BASE}${path}`, { cache: 'no-store', ...init })
  if (!r.ok) throw await readApiError(r, fallback)
  return (r.status === 204 ? null : await r.json()) as T
}

// ------------------------------------------------------------------ stream token (WHEP from other computers)
let streamToken: { token: string; until: number } | null = null
let streamTokenRequest: Promise<string | null> | null = null

export const authService = {
  status: () => call<AuthStatus>('/auth/status'),
  setup: (body: { username: string; password: string; name: string; organization: string }) =>
    call<Me>('/auth/setup', { method: 'POST', ...json(body) }, 'setup failed'),
  login: (username: string, password: string) => call<Me>('/auth/login', { method: 'POST', ...json({ username, password }) }, 'sign-in failed'),
  logout: (everywhere = false) => call<{ ok: boolean }>('/auth/logout', { method: 'POST', ...json({ everywhere }) }).finally(() => { streamToken = null; streamTokenRequest = null }),
  me: () => call<Me>('/auth/me'),
  updateMe: (body: { name?: string; current_password?: string; new_password?: string }) => call<Me>('/auth/me', { method: 'PUT', ...json(body) }, 'saving failed'),
  /** Cached until a minute before it expires; concurrent callers (a wall of tiles) share one request. */
  streamToken(): Promise<string | null> {
    if (streamToken && Date.now() < streamToken.until) return Promise.resolve(streamToken.token)
    streamTokenRequest ??= call<{ token: string; expires_in: number }>('/auth/stream-token', { method: 'POST' })
      .then((t) => {
        streamToken = { token: t.token, until: Date.now() + Math.max(30, t.expires_in - 60) * 1000 }
        return t.token
      })
      .catch(() => null)
      .finally(() => { streamTokenRequest = null })
    return streamTokenRequest
  },
}

export const usersService = {
  list: () => call<{ items: Me[] }>('/users').then((r) => r.items),
  create: (body: { username: string; name: string; role: Role; password: string; department?: string | null }) => call<Me>('/users', { method: 'POST', ...json(body) }, 'creating the user failed'),
  update: (username: string, body: Partial<{ name: string; role: Role; enabled: boolean; password: string; department: string | null }>) =>
    call<Me>(`/users/${encodeURIComponent(username)}`, { method: 'PATCH', ...json(body) }, 'saving the user failed'),
  remove: (username: string) => call<null>(`/users/${encodeURIComponent(username)}`, { method: 'DELETE' }, 'deleting the user failed'),
}

export const departmentsService = {
  list: () => call<{ items: Department[]; event_types: EventTypeInfo[] }>('/departments'),
  create: (body: { name: string; event_types: string[]; severity_floor: Severity | null; emails?: string[]; email_enabled?: boolean }) =>
    call<Department>('/departments', { method: 'POST', ...json(body) }, 'creating the department failed'),
  update: (id: string, body: Partial<{ name: string; event_types: string[]; severity_floor: Severity | null; emails: string[]; email_enabled: boolean }>) =>
    call<Department>(`/departments/${encodeURIComponent(id)}`, { method: 'PATCH', ...json(body) }, 'saving the department failed'),
  remove: (id: string) => call<null>(`/departments/${encodeURIComponent(id)}`, { method: 'DELETE' }, 'deleting the department failed'),
}

export const auditService = {
  list: (params: { limit?: number; actor?: string; action?: string } = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v != null && v !== '').map(([k, v]) => [k, String(v)]))
    return call<{ items: AuditEntry[] }>(`/audit?${q}`).then((r) => r.items)
  },
  csvUrl: () => `${API_BASE}/audit/export.csv`,
}

// ------------------------------------------------------------------ session state (AuthGate)
export type GateState = 'loading' | 'setup' | 'login' | 'ready' | 'offline' | 'activate' | 'locked'

interface SessionStore {
  state: GateState
  me: Me | null
  setupAllowedHere: boolean
  license: LicenseStatus | null
  set: (patch: Partial<Pick<SessionStore, 'state' | 'me' | 'setupAllowedHere' | 'license'>>) => void
}

export const useSession = create<SessionStore>((set) => ({ state: 'loading', me: null, setupAllowedHere: true, license: null, set: (patch) => set(patch) }))

export const licenseService = {
  status: () => call<LicenseStatus>('/license/status'),
  activate: (key: string) => call<LicenseStatus>('/license/activate', { method: 'POST', ...json({ key }) }, 'activation failed'),
}

/** The signed-in user (null in mock mode / signed out). */
export const useMe = () => useSession((s) => s.me)
export const useCan = (need: Role) => useSession((s) => (s.state === 'ready' && !s.me) || hasRole(s.me, need))   // sign-in off → all

/** Which screen to show for a status answer (pure: unit-tested). */
export function gateFor(status: AuthStatus): { state: GateState; me: Me | null } {
  if (status.license?.enabled && status.license.state === 'locked') return { state: 'locked', me: null }   // Demo edition: trial over, final
  if (status.license?.enabled && status.license.state === 'unactivated') return { state: 'activate', me: null }
  if (!status.auth_enabled) return { state: 'ready', me: null }
  if (status.setup_required) return { state: 'setup', me: null }
  if (status.user) return { state: 'ready', me: status.user }
  return { state: 'login', me: null }
}
