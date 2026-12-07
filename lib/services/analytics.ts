// Analytics + events services — contract §2 (algorithms), §3 (sessions), §4 (events).
import { API_BASE } from '@/lib/services/system'
import { ApiError } from '@/lib/services/cameras'
import { apiFetch } from '@/lib/services/auth'

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await apiFetch(`${API_BASE}${path}`, { cache: 'no-store', ...init, headers: { 'Content-Type': 'application/json', ...init?.headers } })
  const body = await response.json().catch(() => null) as ({ error?: { code?: string; message?: string; details?: unknown } } & T) | null
  if (!response.ok) throw new ApiError(response.status, body?.error?.code ?? 'HTTP_ERROR', body?.error?.message ?? `Request failed (${response.status})`)
  return body as T
}

export interface AlgorithmDescriptor {
  id: string
  name: string
  editor: string
  description: string
  required_classes: string[]
  typical_fps: number
  needs_spatial_config: boolean
  caveats: string[]
  defaults: Record<string, unknown>
  overlay_kinds: string[]
  available: boolean
  unavailable_reason?: string | null
  config_schema?: Record<string, unknown>
}

export interface SessionCameraInput {
  camera_id: string
  config: Record<string, unknown>
  mode: 'displayed' | 'headless'
  priority?: number
  target_fps?: number
}

export interface CreateSessionInput {
  algorithm_id: string
  name?: string
  cameras: SessionCameraInput[]
}

export interface ValidationResult {
  valid: boolean
  errors: { camera_id: string | null; path: string; message: string; code: string; session_id?: string }[]
  warnings: { code: string; message: string; camera_id?: string }[]
  capacity: { available_fps: number; requested_fps: number; predicted_effective_fps_per_camera: number; predicted: Record<string, number>; max_displayed: number; measured: boolean; model_loaded: boolean }
}

export interface SessionCamera {
  camera_id: string
  mode: 'displayed' | 'headless'
  priority: number
  target_fps: number
  effective_fps: number
  budget_fps: number
  health: 'ok' | 'starved' | 'stalled' | 'offline'
  last_analysed_at: string | null
  events_count: number
  lag_ms: number | null
  ingest_fps: number
  frames_analysed: number
  last_error: string | null
  /** Algorithm-specific live summary (counting: totals per camera and per line). */
  /** Algorithm-specific live summary (counting totals, people away, proximity levels…). */
  summary: Record<string, unknown> | null
  config: Record<string, unknown>
}

export interface Session {
  id: string
  name: string
  algorithm_id: string
  status: 'starting' | 'running' | 'degraded' | 'paused' | 'stopping' | 'stopped' | 'error'
  created_at: string
  stopped_at: string | null
  cameras: SessionCamera[]
  totals: { cameras: number; displayed: number; headless: number; events: number; avg_effective_fps: number; dropped_frames_pct: number }
}

export interface VmsEvent {
  id: string
  session_id: string
  camera_id: string
  algorithm_id: string
  type: string
  severity: 'info' | 'low' | 'medium' | 'high' | 'critical'
  status: 'new' | 'acknowledged' | 'resolved' | 'false_positive'
  ts: string
  // site-local stamp computed by the backend when the event is created (app/events.py); absent on very old events
  local_date?: string; local_time?: string; tz?: string; tz_abbr?: string; utc_offset?: string
  track_id: number | null
  zone_id: string | null
  confidence: number | null
  dwell_s: number | null
  payload: {
    bbox?: number[]; class?: string; zone_name?: string; entered_at?: string | null; ended_at?: string | null; ongoing?: boolean; total_dwell_s?: number
    // count_increment (batched per line and minute)
    line_id?: string; in?: number; out?: number; by_class?: Record<string, { in: number; out: number }>
    totals?: { in: number; out: number }; crossings_total?: number; window_s?: number
    // evidence clip (app/evidence.py): window and the tracked box over it ([t seconds from clip start, bbox])
    clip?: { start: string; duration_s: number; event_offset_s: number }
    track_path?: [number, number[]][]
  }
  snapshot_url: string | null
  /** pending → ready | failed | unavailable | expired */
  clip_status: string
  clip_url?: string | null
  clip_reason?: string | null
  note: string | null
}

const post = (path: string, body?: unknown) => request<Session>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) })

export const analyticsService = {
  algorithms: () => request<AlgorithmDescriptor[]>('/algorithms'),
  validate: (input: CreateSessionInput) => request<ValidationResult>('/analytics/validate', { method: 'POST', body: JSON.stringify(input) }),
  create: (input: CreateSessionInput) => post('/analytics/sessions', input),
  list: (includeStopped = false) => request<{ items: Session[] }>(`/analytics/sessions?include_stopped=${includeStopped}`).then((b) => b.items),
  get: (id: string) => request<Session>(`/analytics/sessions/${encodeURIComponent(id)}`),
  pause: (id: string) => post(`/analytics/sessions/${encodeURIComponent(id)}/pause`),
  resume: (id: string) => post(`/analytics/sessions/${encodeURIComponent(id)}/resume`),
  stop: (id: string) => post(`/analytics/sessions/${encodeURIComponent(id)}/stop`),
  setDisplaySet: (id: string, cameraIds: string[]) => request<Session>(`/analytics/sessions/${encodeURIComponent(id)}/display-set`, { method: 'PUT', body: JSON.stringify({ camera_ids: cameraIds }) }),
}

export const eventService = {
  list: (params: { camera_id?: string[]; severity?: string[]; status?: string[]; limit?: number } = {}) => {
    const q = new URLSearchParams()
    params.camera_id?.forEach((c) => q.append('camera_id', c))
    params.severity?.forEach((s) => q.append('severity', s))
    params.status?.forEach((s) => q.append('status', s))
    q.set('limit', String(params.limit ?? 50))
    return request<{ items: VmsEvent[]; next_cursor: string | null }>(`/events?${q}`).then((b) => b.items)
  },
  stats: (range = '24h') => request<{ total: number; by_severity: Record<string, number>; per_hour: Record<string, number> }>(`/events/stats?range=${range}`),
  get: (id: string) => request<VmsEvent>(`/events/${encodeURIComponent(id)}`),
  update: (id: string, patch: { status?: VmsEvent['status']; note?: string }) => request<VmsEvent>(`/events/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(patch) }),
}

export const thumbUrl = (cameraId: string) => `${API_BASE}/cameras/${encodeURIComponent(cameraId)}/thumb`
export const snapshotUrl = (cameraId: string) => `${API_BASE}/cameras/${encodeURIComponent(cameraId)}/snapshot`

/** 'restricted_zone_intrusion' → 'Restricted zone intrusion' */
export const eventTitle = (type: string) => { const t = type.replace(/_/g, ' '); return t.charAt(0).toUpperCase() + t.slice(1) }
