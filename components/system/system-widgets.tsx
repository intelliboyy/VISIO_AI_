'use client'

import { ChevronDown } from 'lucide-react'
import { useSelectGpu, useSystemHealth } from '@/lib/hooks/useSystemHealth'
import { useRealtimeStatus } from '@/lib/realtime'
import { healthLevel, overallLevel, serviceIssues, vendorLabel, type GpuMetrics, type HealthLevel, type SystemHealth } from '@/lib/services/system'

const levelText: Record<HealthLevel, string> = { healthy: 'Healthy', elevated: 'Elevated', critical: 'Critical', offline: 'Backend offline' }
const panelText: Record<HealthLevel, string> = { healthy: 'OPERATIONAL', elevated: 'ELEVATED', critical: 'CRITICAL', offline: 'OFFLINE' }

const pct = (value: number | null | undefined) => (value == null ? '--' : `${Math.round(value)}%`)
const width = (value: number | null | undefined) => `${Math.max(0, Math.min(100, value ?? 0))}%`

export interface ResourceRow { name: string; short: string; value: number | null; detail: string }

/** CPU / RAM / GPU rows with real detail strings. GPU row is omitted when the host has none we can read. */
export function resourceRows(health: SystemHealth): ResourceRow[] {
  const { host } = health
  const rows: ResourceRow[] = [
    { name: 'CPU utilization', short: 'CPU', value: health.cpu_pct, detail: `${host.cpu_cores} cores / ${host.cpu_threads} threads · load ${host.load_avg[0].toFixed(2)}` },
    { name: 'Memory usage', short: 'RAM', value: health.ram_pct, detail: `${host.ram_used_gb.toFixed(1)} / ${host.ram_total_gb.toFixed(1)} GB` },
  ]
  if (health.gpu) {
    const vram = health.gpu.mem_used_gb != null && health.gpu.mem_total_gb != null ? ` · VRAM ${health.gpu.mem_used_gb.toFixed(1)} / ${health.gpu.mem_total_gb.toFixed(1)} GB` : ''
    const temp = health.gpu.temp_c != null ? ` · ${health.gpu.temp_c.toFixed(0)} °C` : ''
    const sensor = health.gpu.util_pct == null ? ' · no utilisation sensor' : ''
    rows.push({ name: 'GPU utilization', short: 'GPU', value: health.gpu.util_pct, detail: `${vendorLabel[health.gpu.vendor]} ${health.gpu.name}${vram}${temp}${sensor}` })
  }
  return rows
}

export function SidebarResources() {
  const { data } = useSystemHealth()
  const rows = data ? resourceRows(data) : [{ short: 'CPU', value: null }, { short: 'RAM', value: null }, { short: 'GPU', value: null }]
  return <div className="sidebar-system" data-level={healthLevel(data)}>
    <div className="sidebar-system-title"><span>{data ? `System resources · ${data.host.hostname}` : 'System resources · offline'}</span><i className="pulse-dot" /></div>
    {rows.map((row) => <div className="resource-row" key={row.short}><span>{row.short}</span><div className="resource-track"><i style={{ width: width(row.value) }} /></div><b>{pct(row.value)}</b></div>)}
    {data && !data.gpu && <div className="resource-row"><span>GPU</span><div className="resource-track" /><b>n/a</b></div>}
  </div>
}

export function HealthPill({ onClick }: { onClick: () => void }) {
  const { data } = useSystemHealth()
  const level = overallLevel(data)
  return <button className="health-pill" data-level={level} aria-label={`System health: ${levelText[level]}. Open system health`} onClick={onClick}>
    <i /><span>{levelText[level]}</span>{data && <span className="health-pill-cpu">CPU {pct(data.cpu_pct)}</span>}<ChevronDown size={12} />
  </button>
}

export function HealthPanel() {
  const { data } = useSystemHealth()
  const level = healthLevel(data)
  return <section className="panel health-panel" data-level={level}>
    <div className="panel-heading compact-heading"><div><h2>System health</h2><p>{data ? `${data.host.hostname} · ${data.host.cpu_model || 'host'}` : 'Waiting for backend…'}</p></div><span className="healthy-label"><i />{panelText[level]}</span></div>
    <div className="health-metrics">
      {data
        ? resourceRows(data).map((item) => <div className="health-metric" key={item.name}><div><span>{item.name}</span><b>{pct(item.value)}</b></div><div className="health-track"><i style={{ width: width(item.value) }} /></div><small>{item.detail}</small></div>)
        : <div className="health-metric"><small>Backend is not reachable at /api/v1. Start it with <code>uvicorn app.main:app</code>.</small></div>}
    </div>
    <div className="health-bottom"><span>Disk free</span><b>{data ? data.disk.free_gb.toFixed(0) : '--'} <small>/ {data ? data.disk.total_gb.toFixed(0) : '--'} GB</small></b><div className="capacity-track"><i style={{ width: width(data?.disk.used_pct) }} /></div></div>
  </section>
}

export function StatusbarConnection() {
  const { data, isError } = useSystemHealth()
  const connected = Boolean(data) && !isError
  return <>
    <span className="connection-state" data-level={connected ? 'healthy' : 'offline'}><i />{connected ? 'Connected' : 'Backend offline'}</span>
    <span className="mock-chip" data-level={connected ? 'healthy' : 'offline'}>{connected ? 'LIVE HOST METRICS' : 'NO DATA'}</span>
  </>
}

export function StatusbarLatency() {
  const { data } = useSystemHealth()
  return <span>API <b>{data ? `${data.rtt_ms} ms` : '--'}</b></span>
}

function gpuOptionLabel(gpu: GpuMetrics): string {
  return `${vendorLabel[gpu.vendor]} ${gpu.name} · ${gpu.id}${gpu.util_pct == null ? ' · no utilisation sensor' : ''}`
}

/** Dropdown to choose which GPU the dashboard reports (persisted server-side). */
export function GpuPicker({ compact = false }: { compact?: boolean }) {
  const { data } = useSystemHealth()
  const select = useSelectGpu()
  const gpus = data?.gpus ?? []
  if (!data) return <span className="gpu-picker-empty">Backend offline</span>
  if (gpus.length === 0) return <span className="gpu-picker-empty">No GPU detected</span>
  return <span className="gpu-picker">
    <select aria-label="GPU device" value={data.gpu_selected_id ?? ''} disabled={select.isPending || gpus.length < 2} onChange={(event) => select.mutate(event.target.value)}>
      {gpus.map((gpu) => <option key={gpu.id} value={gpu.id}>{compact ? `${vendorLabel[gpu.vendor]} ${gpu.name}` : gpuOptionLabel(gpu)}</option>)}
    </select>
    {select.isError && <small className="gpu-picker-error" role="alert">{select.error.message}</small>}
  </span>
}

const fmt = (value: number | null, unit: string, digits = 0) => (value == null ? '—' : `${value.toFixed(digits)}${unit}`)

/** Every detected GPU with its live readings; "Use" switches the dashboard to it. */
export function GpuDevicesTable() {
  const { data } = useSystemHealth()
  const select = useSelectGpu()
  const gpus = data?.gpus ?? []
  return <section className="ops-panel gpu-devices-panel">
    <div className="ops-panel-heading"><div><h2>GPU devices</h2><p>Detected via sysfs, nvidia-smi or Intel RC6 residency · choose which one the dashboard reports</p></div><span className="ops-badge">{gpus.length} detected</span></div>
    {gpus.length === 0 ? <div className="ops-empty"><b>{data ? 'No GPU detected on this host' : 'Backend offline'}</b></div> : <div className="ops-table-wrap"><table className="ops-table">
      <thead><tr><th>Device</th><th>PCI slot</th><th>Driver</th><th>Utilisation</th><th>Memory</th><th>Temp</th><th>Clock</th><th><span className="sr-only">Select</span></th></tr></thead>
      <tbody>{gpus.map((gpu) => {
        const selected = gpu.id === data?.gpu_selected_id
        return <tr key={gpu.id} aria-selected={selected}>
          <td><b>{vendorLabel[gpu.vendor]} {gpu.name}</b></td>
          <td><code>{gpu.id}</code></td>
          <td>{gpu.driver ?? '—'}</td>
          <td>{fmt(gpu.util_pct, '%')}{gpu.util_source && <small className="gpu-source"> {gpu.util_source}</small>}</td>
          <td>{gpu.mem_used_gb != null && gpu.mem_total_gb != null ? `${gpu.mem_used_gb.toFixed(1)} / ${gpu.mem_total_gb.toFixed(1)} GB` : '—'}</td>
          <td>{fmt(gpu.temp_c, ' °C')}</td>
          <td>{gpu.freq_mhz != null ? `${gpu.freq_mhz.toFixed(0)}${gpu.freq_max_mhz ? ` / ${gpu.freq_max_mhz.toFixed(0)}` : ''} MHz` : '—'}</td>
          <td>{selected ? <span className="ops-result ops-result-success"><i />In use</span> : <button type="button" className="ops-secondary-button" disabled={select.isPending} onClick={() => select.mutate(gpu.id)}>Use</button>}</td>
        </tr>
      })}</tbody>
    </table></div>}
  </section>
}

const statusLabel: Record<HealthLevel, string> = { healthy: 'SYSTEM ONLINE', elevated: 'NEEDS ATTENTION', critical: 'SYSTEM DEGRADED', offline: 'BACKEND OFFLINE' }
const statusSentence: Record<HealthLevel, string> = { healthy: 'All systems operational', elevated: 'Some services need attention', critical: 'Service problems detected', offline: 'Backend not reachable' }

/** Replaces the hardcoded "SYSTEM ONLINE" / "All systems operational" labels. */
export function SystemStatusLabel({ variant = 'label', className }: { variant?: 'label' | 'sentence'; className?: string }) {
  const { data } = useSystemHealth()
  const level = overallLevel(data)
  // Only resources (CPU/RAM/GPU/disk) are hot, services are fine → say so instead of "degraded".
  const resourcesOnly = level !== 'offline' && level !== 'healthy' && serviceIssues(data).length === 0
  const text = resourcesOnly ? (variant === 'label' ? 'HIGH LOAD' : 'Services operational · host under high load') : variant === 'label' ? statusLabel[level] : statusSentence[level]
  return <span className={className} data-level={level} title={data ? `CPU ${pct(data.cpu_pct)} (10 s avg ${pct(data.cpu_avg_pct)}) · RAM ${pct(data.ram_pct)} · disk ${pct(data.disk.used_pct)} · ${data.cameras.online}/${data.cameras.total} cameras online` : undefined}><i />{text}</span>
}

/** Settings → Connection: what the UI is actually connected to. */
export function ConnectionStatus() {
  const { data, isError } = useSystemHealth()
  const ok = Boolean(data) && !isError
  const mock = process.env.NEXT_PUBLIC_USE_MOCK !== 'false'
  return <>
    <div className="ops-connection-card" data-level={ok ? 'healthy' : 'offline'}><span className="ops-status-indicator" /><div><b>{ok ? 'Backend connected' : 'Backend not reachable'}</b><p>{ok && data ? `API /api/v1 → ${data.host.hostname} · ${data.rtt_ms} ms round trip` : 'Start the FastAPI backend on port 8000 (see backend/README.md).'}</p></div><span className="ops-badge">{ok ? 'CONNECTED' : 'OFFLINE'}</span></div>
    {data && <div className="ops-info-card"><b>Media server</b><p>{data.mediamtx.reachable ? `MediaMTX reachable · ${data.mediamtx.paths_ready}/${data.mediamtx.paths_total} streams ready · ${data.mediamtx.webrtc_sessions} live viewers · ${data.mediamtx.bitrate_mbps.toFixed(1)} Mb/s in` : 'MediaMTX is not reachable — live video and snapshots are unavailable.'}</p></div>}
    <div className="ops-info-card"><b>Data source</b><p>{mock ? 'Mock mode: built-in demo cameras (NEXT_PUBLIC_USE_MOCK is not "false").' : 'Live mode: cameras and metrics come from the backend (NEXT_PUBLIC_USE_MOCK=false).'}</p></div>
  </>
}

const linkText: Record<string, string> = { idle: 'Live link idle', connecting: 'Live link connecting…', connected: 'Live link', reconnecting: 'Live link reconnecting', offline: 'Live link offline' }

/** WebSocket connection indicator (spec: connected / reconnecting n / offline). */
export function RealtimeIndicator({ className }: { className?: string }) {
  const status = useRealtimeStatus()
  if (process.env.NEXT_PUBLIC_USE_MOCK !== 'false') return null
  const level = status.state === 'connected' ? 'healthy' : status.state === 'offline' ? 'critical' : 'elevated'
  return <span className={className ?? 'connection-state'} data-level={level} title={status.lastError ?? undefined}><i />{linkText[status.state]}{status.state === 'reconnecting' ? ` (${status.attempt})` : ''}</span>
}

/** "VMS · AI idle" unless analytics sessions are running. */
export function AiModeChip() {
  const { data } = useSystemHealth()
  const active = data?.capacity.active_sessions ?? 0
  const cams = data?.capacity.analysed_cameras ?? 0
  return <button className="mode-chip" aria-label="AI sessions status" data-level={active ? 'healthy' : undefined}><i />{active ? <>AI <span>·</span> {active} session{active === 1 ? '' : 's'} · {cams} cam{cams === 1 ? '' : 's'}</> : <>VMS <span>·</span> AI idle</>}</button>
}

export function DisplayedCount() {
  const { data } = useSystemHealth()
  return <span>{data?.capacity.displayed_cameras ?? 0}/{data?.capacity.max_displayed ?? 20} displayed analytics</span>
}

/** Dashboard KPI: measured detector latency (p50) from the analytics engine. */
export function InferenceKpi() {
  const { data } = useSystemHealth()
  if (process.env.NEXT_PUBLIC_USE_MOCK !== 'false') return <><div className="kpi-value">42<span> ms</span></div><div className="kpi-foot"><span className="positive">↓ 8 ms</span><span>within 100 ms target</span></div></>
  const inf = data?.inference
  const model = inf?.models?.[0]
  const measured = Boolean(inf?.measured && inf.ms_p50 != null)
  return <><div className="kpi-value">{measured ? Math.round(inf!.ms_p50!) : '—'}<span> ms</span></div>
    <div className="kpi-foot">{measured ? <><span className="accent-text">p95 {Math.round(inf!.ms_p95 ?? 0)} ms</span><span>· {inf!.throughput_fps} fps capacity</span></> : <span>{model ? `${model.name} loaded · idle` : 'no model loaded'}</span>}</div></>
}

/** Dashboard KPI: active analytics sessions and analysed cameras. */
export function AnalyticsKpi() {
  const { data } = useSystemHealth()
  if (process.env.NEXT_PUBLIC_USE_MOCK !== 'false') return <><div className="kpi-value">3<span> sessions</span></div><div className="kpi-foot"><span className="accent-text">12 cameras</span><span>· 2 algorithms</span></div></>
  const cap = data?.capacity
  const sessions = cap?.active_sessions ?? 0
  return <><div className="kpi-value">{sessions}<span> session{sessions === 1 ? '' : 's'}</span></div>
    <div className="kpi-foot">{sessions ? <><span className="accent-text">{cap?.analysed_cameras ?? 0} cameras</span><span>· {cap?.displayed_cameras ?? 0} displayed · {Math.round(cap?.used_pct ?? 0)}% capacity</span></> : <span>no analytics sessions running</span>}</div></>
}
