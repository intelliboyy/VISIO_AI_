// Camera service — contract §1 (`/api/v1/cameras`, `/usb-devices`, `/media-files`).
// The backend is the single source of truth; credentials only ever travel browser → backend.
import type { Camera, CameraStatus, SourceType } from '@/lib/mock/cameras'
import { API_BASE } from '@/lib/services/system'
import { apiFetch } from '@/lib/services/auth'

export interface ApiCamera {
  id: string
  name: string
  source_type: SourceType
  source_uri: string
  sub_uri: string | null
  usb: { device: string; width: number; height: number; fps: number } | null
  file: { path: string; loop: boolean } | null
  group: string
  area: string
  tags: string[]
  enabled: boolean
  status: CameraStatus
  status_reason: string | null
  resolution: { w: number; h: number } | null
  fps: number | null
  codec: string | null
  has_substream: boolean
  stream: Camera['stream']
  analytics: { session_id: string | null; algorithm_id: string | null; mode: 'none' | 'headless' | 'displayed' }
  last_seen: string | null
  created_at: string
  transport?: 'tcp' | 'udp' | null
  transcoding?: boolean
  transcoding_note?: string | null
  accept_self_signed?: boolean
}

export interface CameraInput {
  id?: string
  new_id?: string
  name?: string
  source_type?: SourceType
  source_uri?: string
  sub_uri?: string | null
  username?: string
  password?: string
  usb?: { device: string; width: number; height: number; fps: number }
  file?: { path: string; loop: boolean }
  group?: string
  area?: string
  tags?: string[]
  enabled?: boolean
  recent_id?: string
  accept_self_signed?: boolean
}

export interface ProbeResult {
  ok: boolean
  resolution: { w: number; h: number } | null
  fps: number | null
  codec: string | null
  profile?: string | null
  latency_ms: number | null
  error: string | null
  error_code: string | null
  warnings: string[]
  sub?: ProbeResult
}

export interface UsbDevice { device: string; name: string; formats: { w: number; h: number; fps: number[]; pixel_formats: string[] }[] }
export interface MediaFile { path: string; size_mb: number }
export interface RecentRtsp { id: string; label: string; source_uri: string; sub_uri: string | null; transport: string | null; codec: string | null; resolution: { w: number; h: number } | null; camera_name: string | null; last_connected_at: string }
export interface RecentUsb { id: string; label: string; device: string; mode: { width: number; height: number; fps: number } | null; camera_name: string | null; last_connected_at: string }
export interface RecentSources { rtsp: RecentRtsp[]; usb: RecentUsb[] }
export interface UrlPreview { uri: string; valid: boolean; public_internet: boolean; secure: boolean }
export interface VendorPath { vendor: string; main: string; sub: string }

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string) { super(message) }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await apiFetch(`${API_BASE}${path}`, { cache: 'no-store', ...init, headers: { 'Content-Type': 'application/json', ...init?.headers } })
  if (response.status === 204) return undefined as T
  const body = await response.json().catch(() => null) as ({ error?: { code?: string; message?: string } } & T) | null
  if (!response.ok) {
    // FastAPI request-validation errors come back as {detail:[...]}; our own errors as {error:{code,message}}
    const detail = (body as unknown as { detail?: { msg?: string; loc?: string[] }[] } | null)?.detail
    const message = body?.error?.message ?? (Array.isArray(detail) ? detail.map((d) => `${d.loc?.slice(-1)[0] ?? ''}: ${d.msg ?? ''}`).join('; ') : `Request failed (${response.status})`)
    throw new ApiError(response.status, body?.error?.code ?? 'HTTP_ERROR', message)
  }
  return body as T
}

/** Map the contract camera to the UI's Camera shape (scene is a UI-only placeholder field). */
export function toUiCamera(api: ApiCamera): Camera {
  return {
    id: api.id, name: api.name, area: api.area, group: api.group, source_type: api.source_type, source_uri: api.source_uri,
    tags: api.tags, status: api.status, resolution: api.resolution, fps: api.fps, codec: api.codec ? api.codec.toUpperCase().replace('H264', 'H.264').replace('HEVC', 'H.265') : null,
    has_substream: api.has_substream, scene: 'gate', stream: api.stream,
    analytics: { algorithm: api.analytics.algorithm_id, mode: api.analytics.mode, session_id: api.analytics.session_id },
    last_seen: api.last_seen, created_at: api.created_at, loop: api.file?.loop,
    sub_uri: api.sub_uri, usb: api.usb, file: api.file, enabled: api.enabled, status_reason: api.status_reason,
    transcoding_note: api.transcoding_note ?? null, transport: api.transport ?? null, accept_self_signed: api.accept_self_signed,
  }
}

export const cameraService = {
  async list(): Promise<Camera[]> {
    const body = await request<{ items: ApiCamera[] }>('/cameras?limit=500')
    return body.items.map(toUiCamera)
  },
  async create(input: CameraInput): Promise<Camera> {
    return toUiCamera(await request<ApiCamera>('/cameras', { method: 'POST', body: JSON.stringify(input) }))
  },
  async update(id: string, input: CameraInput): Promise<Camera> {
    return toUiCamera(await request<ApiCamera>(`/cameras/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(input) }))
  },
  async remove(id: string): Promise<void> {
    await request<void>(`/cameras/${encodeURIComponent(id)}`, { method: 'DELETE' })
  },
  async bulkCreate(rows: CameraInput[]): Promise<{ created: Camera[]; failed: { row: number; error: { code: string; message: string } }[] }> {
    const body = await request<{ created: ApiCamera[]; failed: { row: number; error: { code: string; message: string } }[] }>('/cameras/bulk', { method: 'POST', body: JSON.stringify({ rows }) })
    return { created: body.created.map(toUiCamera), failed: body.failed }
  },
  testConnection(input: CameraInput & { camera_id?: string }): Promise<ProbeResult> {
    return request<ProbeResult>('/cameras/test-connection', { method: 'POST', body: JSON.stringify(input) })
  },
  recentSources(): Promise<RecentSources> {
    return request<RecentSources>('/cameras/recent-sources')
  },
  removeRecent(id: string): Promise<void> {
    return request<void>(`/cameras/recent-sources/${encodeURIComponent(id)}`, { method: 'DELETE' })
  },
  previewUrl(uri: string, username?: string, password?: string): Promise<UrlPreview> {
    return request<UrlPreview>('/cameras/normalize-url', { method: 'POST', body: JSON.stringify({ uri, username: username || undefined, password: password || undefined }) })
  },
  rtspHelp(): Promise<{ vendors: VendorPath[] }> {
    return request<{ vendors: VendorPath[] }>('/cameras/rtsp-help')
  },
  usbDevices(): Promise<UsbDevice[]> {
    return request<UsbDevice[]>('/usb-devices')
  },
  mediaFiles(): Promise<MediaFile[]> {
    return request<MediaFile[]>('/media-files')
  },
}
