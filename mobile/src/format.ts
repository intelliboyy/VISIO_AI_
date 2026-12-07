import type { CameraStatus, SentinelEvent } from './types'

export function eventTimestamp(event: SentinelEvent): string {
  if (event.local_date && event.local_time) {
    return `${event.local_date} ${event.local_time}${event.tz_abbr ? ` ${event.tz_abbr}` : ''}`
  }
  const date = new Date(event.ts)
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString()
}

export function relativeTime(iso: string | null | undefined): string {
  if (!iso) return 'never'
  const then = new Date(iso).getTime()
  if (Number.isNaN(then)) return '—'
  const seconds = Math.max(0, Math.round((Date.now() - then) / 1000))
  if (seconds < 60) return `${seconds}s ago`
  const minutes = Math.round(seconds / 60)
  if (minutes < 60) return `${minutes}m ago`
  const hours = Math.round(minutes / 60)
  if (hours < 24) return `${hours}h ago`
  const days = Math.round(hours / 24)
  return `${days}d ago`
}

export function titleCase(value: string): string {
  return value.replace(/_/g, ' ').replace(/\b\w/g, (letter) => letter.toUpperCase())
}

export function cameraStatusCounts(statuses: CameraStatus[]): Record<CameraStatus, number> {
  const counts: Record<CameraStatus, number> = { online: 0, connecting: 0, degraded: 0, offline: 0 }
  for (const status of statuses) counts[status] = (counts[status] ?? 0) + 1
  return counts
}

export function shortDeviceName(name: string | null): string {
  if (!name) return 'This phone'
  return name.length > 34 ? `${name.slice(0, 31)}…` : name
}
