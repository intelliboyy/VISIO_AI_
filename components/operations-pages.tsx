'use client'

import { useProfile } from '@/lib/services/profile'
import { useUi } from '@/lib/stores/ui-store'
import { useMemo, useState } from 'react'
import { ReportsPage } from '@/components/events/ReportsPage'
import { GpuDevicesTable, resourceRows } from '@/components/system/system-widgets'
import { DetectorRuntimeCard } from '@/components/system/detector-runtime'
import { AuditLogPage, DepartmentsAdminPage, UsersAdminPage } from '@/components/system/security-pages'
import { USE_MOCK } from '@/lib/mock/cameras'
import { useSystemHealth } from '@/lib/hooks/useSystemHealth'
import { formatUptime, healthLevel, levelOf, overallLevel, serviceIssues } from '@/lib/services/system'
import { Activity, ArrowDownToLine, Check, ChevronDown, CirclePause, CirclePlay, Clock3, Cpu, Filter, HardDrive, RefreshCw, Search, ShieldCheck, Square, Video, Wifi } from 'lucide-react'

const auditEntries = [
  { time: '11:24:08', actor: 'Demo admin', action: 'Updated alert threshold', target: 'PPE compliance', result: 'Success' },
  { time: '10:58:31', actor: 'Avery Chen', action: 'Started analytics session', target: 'North campus perimeter', result: 'Success' },
  { time: '10:42:19', actor: 'System', action: 'Camera connection restored', target: 'CAM-014 · Loading Bay', result: 'Automated' },
  { time: '10:16:44', actor: 'Demo admin', action: 'Changed camera retention', target: 'North Campus', result: 'Success' },
  { time: '09:55:02', actor: 'System', action: 'Sign-in attempt blocked', target: 'Unknown device', result: 'Blocked' },
  { time: '09:42:00', actor: 'Demo admin', action: 'Started analytics session', target: 'North campus perimeter', result: 'Success' },
  { time: '09:18:26', actor: 'Morgan Lee', action: 'Added camera to site', target: 'CAM-061 · East Gate', result: 'Success' },
]

export function SystemHealthRoute() {
  const set = useUi((s) => s.set)
  return <HealthPage onOpenSettings={() => set({ settingsOpen: true })} />
}
export function ReportsRoute() { return <ReportsPage /> }
export function AuditRoute() { return USE_MOCK ? <AuditPage /> : <AuditLogPage /> }     // demo data only in mock mode
export function UsersRoute() { return USE_MOCK ? <UsersPage /> : <UsersAdminPage /> }
export function DepartmentsRoute() { return <DepartmentsAdminPage /> }

function PageHeader({ eyebrow, title, description, action, demo }: { eyebrow: string; title: string; description: string; action?: React.ReactNode; demo?: boolean }) {
  return <div className="ops-page-header"><div><span className="ops-eyebrow">{eyebrow}{demo && <span className="demo-chip" title="Sample content: no backend for this page yet">DEMO DATA</span>}</span><h1>{title}</h1><p>{description}</p></div>{action && <div className="ops-page-actions">{action}</div>}</div>
}

function AuditPage() {
  const [query, setQuery] = useState('')
  const [result, setResult] = useState('All results')
  const rows = useMemo(() => auditEntries.filter(item => (result === 'All results' || item.result === result) && `${item.actor} ${item.action} ${item.target}`.toLowerCase().includes(query.toLowerCase())), [query, result])
  const exportCsv = () => {
    const csv = ['Time,Actor,Action,Target,Result', ...rows.map(item => [item.time, item.actor, item.action, item.target, item.result].map(value => `"${value.replaceAll('"', '""')}"`).join(','))].join('\n')
    const link = document.createElement('a')
    link.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }))
    link.download = 'visio-it-audit-log.csv'
    link.click()
    URL.revokeObjectURL(link.href)
  }
  return <div className="ops-page">
    <PageHeader eyebrow="SYSTEM · SECURITY" title="Audit log" demo description="A searchable record of system and operator activity." action={<button type="button" className="ops-secondary-button" onClick={exportCsv}><ArrowDownToLine aria-hidden="true" />Export CSV</button>} />
    <div className="ops-summary-grid"><SummaryCard label="Events today" value="128" detail="Across this workspace" icon={<Activity />} /><SummaryCard label="Blocked actions" value="3" detail="Reviewed automatically" icon={<ShieldCheck />} /><SummaryCard label="Last activity" value="11:24" detail="Today · local time" icon={<Clock3 />} /></div>
    <section className="ops-panel"><div className="ops-toolbar"><label className="ops-search"><Search aria-hidden="true" /><input value={query} onChange={event => setQuery(event.target.value)} placeholder="Search actor, action, or target" aria-label="Search audit events" /></label><label className="ops-select-wrap"><Filter aria-hidden="true" /><select value={result} onChange={event => setResult(event.target.value)} aria-label="Filter audit events by result"><option>All results</option><option>Success</option><option>Automated</option><option>Blocked</option></select><ChevronDown aria-hidden="true" /></label></div>
      <div className="ops-table-wrap"><table className="ops-table"><thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>Result</th></tr></thead><tbody>{rows.map((item, index) => <tr key={`${item.time}-${index}`}><td><time>{item.time}</time></td><td>{item.actor}</td><td>{item.action}</td><td>{item.target}</td><td><span className={`ops-result ops-result-${item.result.toLowerCase()}`}><i />{item.result}</span></td></tr>)}</tbody></table>{rows.length === 0 && <div className="ops-empty"><Search /><b>No matching activity</b><span>Change the search or result filter to see more.</span></div>}</div>
      <div className="ops-panel-footer"><span>Showing {rows.length} events · Today</span><span>Audit records are read-only</span></div>
    </section>
  </div>
}

function HealthPage({ onOpenSettings }: { onOpenSettings: () => void }) {
  const { data, isError, isFetching, refetch, dataUpdatedAt } = useSystemHealth()
  const health = isError ? undefined : data
  const level = overallLevel(health)
  const issues = serviceIssues(health)
  const resourceLevel = healthLevel(health)
  const updated = dataUpdatedAt ? new Date(dataUpdatedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : 'never'
  const banner: [string, string] = !health ? ['Backend unreachable', 'The API at /api/v1/system/health is not responding.']
    : issues.length ? [level === 'critical' ? 'Service problems detected' : 'Some services need attention', issues.map(issue => issue.message).join(' ')]
    : resourceLevel === 'healthy' ? ['All systems operational', 'Host resources, media server and cameras are healthy.']
    : resourceLevel === 'elevated' ? ['Elevated resource usage', 'One or more host resources are above 75% (disk above 90%).']
    : ['Critical resource pressure', 'One or more host resources are above 90% (disk above 97%).']
  const cards = health ? [
    ...resourceRows(health).map(row => ({ name: row.name, value: row.value ?? 0, detail: `${row.detail} · ${levelOf(row.value ?? 0)}`, icon: row.short === 'RAM' ? <Activity /> : <Cpu /> })),
    { name: 'Storage capacity', value: health.disk.used_pct, detail: `${health.disk.free_gb.toFixed(1)} GB free of ${health.disk.total_gb.toFixed(0)} GB · ${levelOf(health.disk.used_pct, 90, 97)}`, icon: <HardDrive /> },
  ] : []
  type Row = { name: string; detail: string; ok: boolean | null; icon: React.ReactNode }
  const cams = health?.cameras
  const services: Row[] = health && cams ? [
    { name: 'Backend API', detail: `${health.host.hostname} · up ${formatUptime(health.host.uptime_s)} · ${health.rtt_ms} ms round trip`, ok: true, icon: <Check /> },
    { name: 'Media server (MediaMTX)', detail: health.mediamtx.reachable ? `${health.mediamtx.paths_ready} of ${health.mediamtx.paths_total} streams ready · ${health.mediamtx.webrtc_sessions} live viewer${health.mediamtx.webrtc_sessions === 1 ? '' : 's'} · ${health.mediamtx.readers} readers · ${health.mediamtx.bitrate_mbps.toFixed(1)} Mb/s in` : 'Not reachable on 127.0.0.1:9997', ok: health.mediamtx.reachable, icon: <Wifi /> },
    { name: 'Camera ingest', detail: cams.total === 0 ? 'No cameras registered' : `${cams.online} of ${cams.total} online${cams.degraded ? ` · ${cams.degraded} degraded` : ''}${cams.offline ? ` · ${cams.offline} offline` : ''}${cams.connecting ? ` · ${cams.connecting} connecting` : ''}${cams.disabled ? ` · ${cams.disabled} disabled` : ''}`, ok: cams.total === 0 ? null : cams.problems.length === 0, icon: <Video /> },
    { name: 'Evidence storage', detail: `${health.disk.free_gb.toFixed(1)} GB free (${health.disk.used_pct.toFixed(0)}% used) on ${health.disk.path}`, ok: health.disk.used_pct < 90, icon: <HardDrive /> },
    { name: 'Network', detail: `↓ ${health.host.net_rx_mbps.toFixed(2)} Mb/s · ↑ ${health.host.net_tx_mbps.toFixed(2)} Mb/s (all interfaces)`, ok: true, icon: <Wifi /> },
    (() => {
      const rt = health.inference.runtime
      const model = health.inference.models?.find((m) => m.name === rt?.model) ?? health.inference.models?.[0]
      const where = model?.runtime === 'onnxruntime-cpu' ? `CPU · ${model.threads} threads` : (model?.device ?? model?.runtime ?? '')
      const detail = rt?.state === 'benchmarking' || rt?.state === 'pending' ? 'Benchmarking this hardware to choose the detector…'
        : !model ? 'No model loaded (loads on the first detection session)'
        : `${model.name} ${model.input.join('×')} · ${where} · ${health.inference.measured ? `${health.inference.ms_p50 ?? '—'} ms p50 / ${health.inference.ms_p95 ?? '—'} ms p95 · ${health.inference.throughput_fps} fps capacity · worker ${health.inference.worker_busy_pct ?? 0}% busy` : `warm-up ${model.warm_ms ?? '—'} ms`}`
      return { name: 'Analytics inference', detail, ok: model ? true : null, icon: <Cpu /> }
    })(),
  ] : []
  const available = services.filter(item => item.ok).length
  const checked = services.filter(item => item.ok !== null).length
  return <div className="ops-page">
    <PageHeader eyebrow="SYSTEM · OBSERVABILITY" title="System health" description="Live status and capacity of the host running the video platform." action={<><button type="button" className="ops-secondary-button" onClick={onOpenSettings}>Health settings</button><button type="button" className="ops-primary-button" onClick={() => void refetch()} disabled={isFetching}><RefreshCw aria-hidden="true" className={isFetching ? 'ops-spin' : ''} />Refresh</button></>} />
    <div className="ops-health-banner" data-level={level}><span className="ops-health-icon"><ShieldCheck /></span><div><b>{banner[0]}</b><p>{banner[1]}</p></div><span className="ops-health-updated">Updated {updated} · every 2 s</span></div>
    <div className="ops-health-metrics">{cards.map(item => <article className="ops-health-card" key={item.name}><div className="ops-health-card-title"><span>{item.icon}{item.name}</span><b>{Math.round(item.value)}%</b></div><div className="ops-meter"><i style={{ width: `${Math.min(100, item.value)}%` }} /></div><small>{item.detail}</small></article>)}</div>
    <section className="ops-panel ops-service-panel"><div className="ops-panel-heading"><div><h2>Service status</h2><p>Live checks of each component</p></div><span className="ops-badge is-live"><i />{available} of {checked} healthy</span></div>{services.length === 0 && <div className="ops-empty"><b>No data</b></div>}{services.map(item => <div className="ops-service-row" key={item.name}><span className="ops-service-icon">{item.icon}</span><div><b>{item.name}</b><small>{item.detail}</small></div><span className={`ops-result ${item.ok ? 'ops-result-success' : item.ok === false ? 'ops-result-blocked' : 'ops-result-automated'}`}><i />{item.ok ? 'Operational' : item.ok === false ? 'Problem' : item.name === 'Camera ingest' ? 'Idle' : 'Not running'}</span></div>)}</section>
    {cams && cams.problems.length > 0 && <section className="ops-panel"><div className="ops-panel-heading"><div><h2>Cameras needing attention</h2><p>From the stream monitor (updated every 5 s)</p></div><span className="ops-badge">{cams.problems.length}</span></div><div className="problem-list">{cams.problems.map(cam => <div className="problem-row" key={cam.id}><code>{cam.id}</code><span>{cam.name}<br /><small>{cam.reason ?? '—'}</small></span><span className={`ops-result ${cam.status === 'offline' ? 'ops-result-blocked' : 'ops-result-automated'}`}><i />{cam.status}</span></div>)}</div></section>}
    <DetectorRuntimeCard />
    <GpuDevicesTable />
  </div>
}

function UsersPage() {
  const [query, setQuery] = useState('')
  const [notice, setNotice] = useState('')
  const profile = useProfile()
  const domain = `${(profile.organization ?? 'example').toLowerCase().replace(/[^a-z0-9]+/g, '') || 'example'}.example`
  const mail = (n: string) => `${n.toLowerCase().replace(/[^a-z]+/g, '.').replace(/^\.|\.$/g, '')}@${domain}`
  const users = [{ name: profile.name, email: mail(profile.name), role: 'Administrator', lastActive: 'Active now' }, { name: 'Avery Chen (demo)', email: mail('Avery Chen'), role: 'Operator', lastActive: '12 min ago' }, { name: 'Morgan Lee (demo)', email: mail('Morgan Lee'), role: 'Viewer', lastActive: 'Yesterday' }].filter(user => `${user.name} ${user.email} ${user.role}`.toLowerCase().includes(query.toLowerCase()))
  return <div className="ops-page"><PageHeader eyebrow="SYSTEM · ACCESS CONTROL" title="Users" demo description="Review workspace members and their assigned access roles." action={<button className="ops-primary-button" type="button" onClick={() => setNotice('User invitations are managed by your workspace administrator.')}>+ Invite user</button>} />{notice && <p className="ops-inline-status" role="status">{notice}</p>}<section className="ops-panel"><div className="ops-toolbar"><label className="ops-search"><Search aria-hidden="true" /><input value={query} onChange={event => setQuery(event.target.value)} placeholder="Search users" aria-label="Search users" /></label><span className="ops-panel-note">{users.length} members</span></div><div className="ops-table-wrap"><table className="ops-table"><thead><tr><th>Name</th><th>Email</th><th>Role</th><th>Last active</th><th><span className="sr-only">Status</span></th></tr></thead><tbody>{users.map(user => <tr key={user.email}><td><b>{user.name}</b></td><td>{user.email}</td><td><span className="ops-role-badge">{user.role}</span></td><td>{user.lastActive}</td><td><span className="ops-result ops-result-success"><i />Active</span></td></tr>)}</tbody></table>{users.length === 0 && <div className="ops-empty"><Search /><b>No users found</b></div>}</div></section></div>
}

function SummaryCard({ label, value, detail, icon }: { label: string; value: string; detail: string; icon: React.ReactNode }) {
  return <article className="ops-summary-card"><span className="ops-summary-icon">{icon}</span><small>{label}</small><b>{value}</b><span>{detail}</span></article>
}
