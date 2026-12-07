// System health service — `GET /api/v1/system/health` (contract §5).
// Requests go to the same origin; next.config.mjs rewrites /api/v1/* to the FastAPI backend.

import { apiFetch } from '@/lib/services/auth'
export type GpuVendor = 'amd' | 'nvidia' | 'intel' | 'other'

/** One detected GPU. Any metric the host cannot expose is null (never estimated). */
export interface GpuMetrics {
  id: string // PCI slot, e.g. "0000:03:00.0"
  vendor: GpuVendor
  name: string
  driver: string | null
  util_pct: number | null
  /** sysfs (AMD) · nvidia-smi · rc6 (Intel idle-residency estimate) */
  util_source: 'sysfs' | 'nvidia-smi' | 'rc6' | null
  mem_pct: number | null
  mem_used_gb: number | null
  mem_total_gb: number | null
  temp_c: number | null
  freq_mhz: number | null
  freq_max_mhz: number | null
}

export interface SystemHealth {
  cpu_pct: number
  /** 10 s moving average — used for alert levels (no flapping on single spikes). */
  cpu_avg_pct?: number
  ram_pct: number
  /** The device selected with the GPU picker. */
  gpu: GpuMetrics | null
  gpus: GpuMetrics[]
  gpu_selected_id: string | null
  inference: { ms_p50: number | null; ms_p95: number | null; throughput_fps: number; measured?: boolean; worker_busy_pct?: number; models?: { name: string; input: number[]; threads: number; warm_ms: number | null; runtime: string; device?: string }[]; runtime?: { state: string; model?: string; device?: string; ep?: string; latency_ms?: number; target_fps?: number; meets_target?: boolean } | null }
  ingest: { cameras_decoding: number; decode_fps_total: number; dropped_pct: number }
  mediamtx: { reachable: boolean; paths_ready: number; paths_total: number; readers: number; webrtc_sessions: number; bitrate_mbps: number }
  cameras: {
    online: number; connecting: number; degraded: number; offline: number; total: number; disabled: number
    problems: { id: string; name: string; status: 'connecting' | 'degraded' | 'offline'; reason: string | null }[]
  }
  disk: { path: string; used_pct: number; free_gb: number; total_gb: number; evidence_free_gb: number }
  ws_clients: number
  capacity: { max_sustainable_analysis_fps: number; used_pct: number; measured?: boolean; requested_fps?: number; allocated_fps?: number; worker_busy_pct?: number; active_sessions?: number; analysed_cameras?: number; displayed_cameras?: number; max_displayed?: number }
  host: {
    hostname: string
    cpu_model: string
    cpu_cores: number
    cpu_threads: number
    load_avg: [number, number, number]
    ram_used_gb: number
    ram_total_gb: number
    net_rx_mbps: number
    net_tx_mbps: number
    uptime_s: number
  }
  ts: number
  /** Added client-side: round-trip time of this request in ms. */
  rtt_ms: number
}

export { API_BASE } from '@/lib/services/base'
import { API_BASE } from '@/lib/services/base'

export async function getSystemHealth(signal?: AbortSignal): Promise<SystemHealth> {
  const started = performance.now()
  const response = await apiFetch(`${API_BASE}/system/health`, { signal, cache: 'no-store' })
  if (!response.ok) throw new Error(`System health request failed (${response.status})`)
  const body = (await response.json()) as Omit<SystemHealth, 'rtt_ms'>
  return { ...body, rtt_ms: Math.round(performance.now() - started) }
}

export async function selectGpu(deviceId: string): Promise<void> {
  const response = await apiFetch(`${API_BASE}/system/gpus/selected`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ device_id: deviceId }),
  })
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { error?: { message?: string } } | null
    throw new Error(body?.error?.message ?? `Selecting GPU failed (${response.status})`)
  }
}

export const vendorLabel: Record<GpuVendor, string> = { amd: 'AMD', nvidia: 'NVIDIA', intel: 'Intel', other: 'Other' }

export type HealthLevel = 'healthy' | 'elevated' | 'critical' | 'offline'

/** One overall level from the worst resource. Disk is judged on used %. */
export function healthLevel(health: SystemHealth | undefined): HealthLevel {
  if (!health) return 'offline'
  const peaks = [health.cpu_avg_pct ?? health.cpu_pct, health.ram_pct, health.gpu?.util_pct ?? 0]
  if (peaks.some((value) => value >= 90) || health.disk.used_pct >= 97) return 'critical'
  if (peaks.some((value) => value >= 75) || health.disk.used_pct >= 90) return 'elevated'
  return 'healthy'
}

export interface ServiceIssue { severity: 'elevated' | 'critical'; message: string }

/** Problems with services (not resources): media server down, cameras not online. */
export function serviceIssues(health: SystemHealth | undefined): ServiceIssue[] {
  if (!health) return []
  const issues: ServiceIssue[] = []
  if (!health.mediamtx.reachable) issues.push({ severity: 'critical', message: 'Media server (MediaMTX) is not reachable — no live video or snapshots.' })
  const { offline, degraded, total } = health.cameras
  if (total > 0 && offline === total) issues.push({ severity: 'critical', message: `All ${total} cameras are offline.` })
  else if (offline + degraded > 0) issues.push({ severity: 'elevated', message: `${offline + degraded} of ${total} cameras need attention (${offline} offline, ${degraded} degraded).` })
  return issues
}

const rank: Record<HealthLevel, number> = { healthy: 0, elevated: 1, critical: 2, offline: 3 }

/** Worst of resource level and service issues — used by the health pill and banners. */
export function overallLevel(health: SystemHealth | undefined): HealthLevel {
  if (!health) return 'offline'
  return serviceIssues(health).reduce<HealthLevel>((level, issue) => (rank[issue.severity] > rank[level] ? issue.severity : level), healthLevel(health))
}

export function levelOf(value: number, elevated = 75, critical = 90): 'Normal' | 'Elevated' | 'Critical' {
  return value >= critical ? 'Critical' : value >= elevated ? 'Elevated' : 'Normal'
}

export function formatUptime(seconds: number): string {
  const days = Math.floor(seconds / 86_400)
  const hours = Math.floor((seconds % 86_400) / 3_600)
  const minutes = Math.floor((seconds % 3_600) / 60)
  return days > 0 ? `${days}d ${hours}h` : hours > 0 ? `${hours}h ${minutes}m` : `${minutes}m`
}
