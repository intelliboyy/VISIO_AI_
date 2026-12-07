export type Role = 'viewer' | 'operator' | 'admin'
export type Severity = 'info' | 'low' | 'medium' | 'high' | 'critical'
export type CameraStatus = 'online' | 'connecting' | 'offline' | 'degraded'
export type EventStatus = 'new' | 'acknowledged' | 'resolved' | 'false_positive'

export interface User {
  username: string
  name: string
  role: Role
  enabled: boolean
  department?: string | null
  department_name?: string | null
}

export interface Tokens {
  access_token: string
  refresh_token: string
  expires_in: number
  refresh_expires_in: number
}

export interface AuthStatus {
  auth_enabled: boolean
  setup_required: boolean
  setup_allowed_here: boolean
  user: User | null
}

export interface Camera {
  id: string
  name: string
  area: string
  group: string
  tags: string[]
  enabled: boolean
  status: CameraStatus
  status_reason: string | null
  resolution: { w: number; h: number } | null
  fps: number | null
  codec: string | null
  last_seen: string | null
}

export interface CameraStatusSnapshot {
  camera_id: string
  name: string
  status: CameraStatus | 'unknown'
  ts: string
}

export interface SentinelEvent {
  id: string
  ts: string
  local_date?: string
  local_time?: string
  tz_abbr?: string
  camera_id: string
  algorithm_id: string
  type: string
  severity: Severity
  status: EventStatus
  note: string | null
  snapshot_url: string | null
  clip_status: string
  payload: {
    source?: string
    ongoing?: boolean
    camera_status?: CameraStatusSnapshot[]
    camera_status_summary?: Record<string, number>
    device?: string | null
    location?: { lat: number; lon: number } | null
    [key: string]: unknown
  }
}

export interface EventStats {
  total: number
  by_severity: Record<string, number>
  by_status: Record<string, number>
}

export interface PendingEvent {
  id: string
  photoUri: string
  cameraId: string
  severity: Severity
  note: string
  capturedAt: string
  cameraStatus: CameraStatusSnapshot[]
  device: string
  latitude?: number
  longitude?: number
  lastError?: string
}

export interface UploadInput {
  photoUri: string
  cameraId: string
  severity: Severity
  note: string
  capturedAt: string
  cameraStatus: CameraStatusSnapshot[]
  device: string
  latitude?: number
  longitude?: number
}

export const SEVERITIES: Severity[] = ['low', 'medium', 'high', 'critical']
export const SEVERITY_LABEL: Record<Severity, string> = {
  info: 'Info',
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  critical: 'Critical',
}
export const STATUS_LABEL: Record<CameraStatus, string> = {
  online: 'Online',
  connecting: 'Connecting',
  degraded: 'Degraded',
  offline: 'Offline',
}
export const EVENT_STATUS_LABEL: Record<EventStatus, string> = {
  new: 'New',
  acknowledged: 'Acknowledged',
  resolved: 'Resolved',
  false_positive: 'False positive',
}
