'use client'

import { useCan } from '@/lib/services/auth'
import { sessionHref } from '@/lib/routes'
import { memo, useEffect, useMemo, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useQuery } from '@tanstack/react-query'
import { eventService } from '@/lib/services/analytics'
import { AnalyticsKpi, HealthPanel, InferenceKpi } from '@/components/system/system-widgets'
import { USE_MOCK, type Camera as CameraRecord } from '@/lib/mock/cameras'
import { CameraPlayer } from '@/components/video/CameraPlayer'
import { EventsTodayValue, RecentEventsList } from '@/components/system/event-widgets'
import { OrgName } from '@/components/profile-badges'
import { useDismiss } from '@/components/ui/use-dismiss'
import { useCameraStore } from '@/lib/stores/camera-store'
import { useUi } from '@/lib/stores/ui-store'
import { useWallStore } from '@/lib/stores/wall-store'
import { Activity, AlertTriangle, Camera, ChevronRight, Filter, Maximize2, SlidersHorizontal, Sparkles, Video, Wifi, X } from 'lucide-react'

type CameraState = 'online' | 'degraded' | 'offline'
type CameraItem = { id: string; name: string; area: string; state: CameraState; scene: string; objects: number; record: CameraRecord }
const viewCache = new WeakMap<CameraRecord, CameraItem>()
function toDashboardCamera(camera: CameraRecord, index: number): CameraItem {
  const cached = viewCache.get(camera)
  if (cached) return cached
  const state: CameraState = camera.status === 'connecting' ? 'degraded' : camera.status
  const scene = camera.scene === 'weighbridge' ? 'yard' : camera.scene === 'corridor' ? 'control' : camera.scene
  // Real mode: no invented detections — object counts come from analytics sessions (none yet).
  const objects = !USE_MOCK || state === 'offline' ? 0 : camera.analytics.mode === 'none' ? index % 2 : 1 + index % 3
  const view = { id: camera.id, name: camera.name, area: camera.area, state, scene, objects, record: camera }
  viewCache.set(camera, view)
  return view
}
const Scene = memo(function Scene({ camera, index }: { camera: CameraItem; index: number }) {
  return <div className={`scene scene-${camera.scene}`} aria-label={`Simulated video feed from ${camera.name}`}>
    {camera.objects > 0 && <div className="detection-box box-a"><span>PERSON · {Math.round(90 + index % 9)}%</span></div>}
    {camera.objects > 1 && <div className="detection-box box-b"><span>VEHICLE · 96%</span></div>}
    <div className="scene-top"><span className="rec"><i />REC</span><span>1920×1080 <b>·</b> {camera.state === 'offline' ? '--' : '24'} FPS</span></div>
    <div className="scene-bottom"><span>{camera.id} <b>·</b> LIVE</span><span className="scene-location">{camera.area ? camera.area.toUpperCase() : 'LIVE FEED'}</span></div>
    {camera.state === 'offline' && <div className="offline-overlay"><Wifi /><span>Signal unavailable</span></div>}
  </div>
})

/** Real mode: live WHEP video within the budget, else a refreshed snapshot. Mock mode: the drawn demo scene. */
const CameraView = memo(function CameraView({ camera, index, live, quality = 'tile' }: { camera: CameraItem; index: number; live: boolean; quality?: 'tile' | 'focus' }) {
  if (USE_MOCK) return <Scene camera={camera} index={index} />
  return <CameraPlayer camera={camera.record} quality={quality} mode={live && camera.state !== 'offline' ? 'live' : 'snapshot'} />
})

function MiniChart({ values, color = 'var(--accent)' }: { values: number[]; color?: string }) {
  if (!USE_MOCK) return null
  const points = values.map((v, i) => `${(i / (values.length - 1)) * 100},${32 - v * 0.28}`).join(' ')
  return <svg className="mini-chart" viewBox="0 0 100 34" preserveAspectRatio="none" aria-hidden="true"><polyline points={points} fill="none" stroke={color} strokeWidth="1.8" vectorEffect="non-scaling-stroke" /></svg>
}

/** Demo-only series. Real mode is driven by /events/stats per_hour below — no invented telemetry. */
const DEMO_ACTIVITY = [4, 3, 2, 2, 3, 6, 11, 16, 14, 10, 13, 18, 15, 12, 16, 20, 17, 12, 9, 7, 10, 13, 11, 8]

/** Activity overview: computed geometry from real hourly event counts (mock mode uses DEMO_ACTIVITY). */
function ActivityChart() {
  const stats = useQuery({ queryKey: ['events-stats'], queryFn: () => eventService.stats('24h'), enabled: !USE_MOCK, staleTime: 30_000 })
  const values = useMemo(() => {
    if (USE_MOCK) return DEMO_ACTIVITY
    const perHour = stats.data?.per_hour ?? {}
    const now = Date.now()
    // Backend keys are substr(ts, 1, 13) of a UTC ISO timestamp, e.g. "2026-11-23T14".
    return Array.from({ length: 24 }, (_, index) => {
      const hour = new Date(now - (23 - index) * 3_600_000)
      return perHour[hour.toISOString().slice(0, 13)] ?? 0
    })
  }, [stats.data])
  const total = USE_MOCK ? DEMO_ACTIVITY.reduce((sum, value) => sum + value, 0) : (stats.data?.total ?? 0)
  const high = USE_MOCK ? 18 : (stats.data?.by_severity?.high ?? 0)
  const critical = USE_MOCK ? 3 : (stats.data?.by_severity?.critical ?? 0)
  const axisMax = Math.max(20, Math.ceil(Math.max(...values, 1) / 20) * 20)
  const ticks = [1, 0.75, 0.5, 0.25, 0].map((fraction) => Math.round(axisMax * fraction))
  const points = values.map((value, index) => `${(index / (values.length - 1)) * 1000},${120 - (value / axisMax) * 108}`)
  const line = `M${points.join(' L')}`
  const area = `${line} L1000,120 L0,120 Z`
  return <section className="panel activity-panel">
    <div className="panel-heading compact-heading"><div><h2>Activity overview</h2><p>Event volume over the last 24 hours</p></div><span className="range-label">Last 24 hours</span></div>
    <div className="activity-chart">
      <div className="chart-labels">{ticks.map((tick) => <span key={tick}>{tick}</span>)}</div>
      <div className="chart-main">
        <div className="chart-gridlines">{[0, 1, 2, 3, 4].map((k) => <i key={k} />)}</div>
        {!USE_MOCK && total === 0 && <div className="chart-empty">No events in the last 24 hours</div>}
        {(USE_MOCK || total > 0) && <svg viewBox="0 0 1000 120" preserveAspectRatio="none" aria-label="Events by hour chart">
          <defs><linearGradient id="areaFill" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor="var(--accent)" stopOpacity=".24"/><stop offset="100%" stopColor="var(--accent)" stopOpacity="0"/></linearGradient></defs>
          <path d={area} fill="url(#areaFill)" />
          <path d={line} fill="none" stroke="var(--accent)" strokeWidth="2" vectorEffect="non-scaling-stroke" />
        </svg>}
        <div className="chart-xlabels">{[23, 19, 15, 11, 7, 3].map((ago) => <span key={ago}>{USE_MOCK ? `${String(23 - ago).padStart(2, '0')}:00` : `${new Date(Date.now() - ago * 3_600_000).getHours().toString().padStart(2, '0')}:00`}</span>)}<span>NOW</span></div>
      </div>
    </div>
    <div className="activity-legend">
      <span><i className="legend-dot"/>All events <b>{total}</b></span>
      <span><i className="legend-dot orange"/>High priority <b>{high}</b></span>
      <span><i className="legend-dot red"/>Critical <b>{critical}</b></span>
      <span className="activity-updated">{USE_MOCK ? 'Latest event · 2 min ago' : total ? 'Live event stream' : 'No events recorded'}</span>
    </div>
  </section>
}

const DEMO_EVENTS = [{ severity: 'critical', title: 'Restricted zone entry', camera: 'CAM-001 · Gate A — Entry Lane 1', time: '2 min ago', kind: 'PERSON DETECTED' }, { severity: 'high', title: 'Vehicle dwell threshold', camera: 'CAM-014 · Loading Bay — Dock 03', time: '18 min ago', kind: 'DWELL TIME · 08:42' }, { severity: 'medium', title: 'PPE compliance check', camera: 'CAM-029 · Warehouse 1 — Aisle 4', time: '32 min ago', kind: 'NO HARD HAT' }, { severity: 'low', title: 'Object left unattended', camera: 'CAM-052 · Weighbridge 2 — Approach', time: '46 min ago', kind: 'UNATTENDED OBJECT' }]
const STATUS_FILTERS = ['All cameras', 'online', 'degraded', 'offline']
const capitalise = (value: string) => value.charAt(0).toUpperCase() + value.slice(1)

function CameraDrawer({ camera }: { camera: CameraItem }) {
  const router = useRouter()
  const set = useUi((s) => s.set)
  return <div className="focus-drawer" role="dialog" aria-label={`${camera.name} detail`}><button type="button" className="drawer-close icon-button" aria-label="Close camera detail" onClick={() => set({ drawerCameraId: null })}><X size={16} /></button><span className="eyebrow">CAMERA FOCUS</span><h2>{camera.name}</h2>{USE_MOCK ? <Scene camera={camera} index={2} /> : <div className="drawer-video"><CameraView camera={camera} index={2} live quality="focus" /></div>}<div className="drawer-stats"><span>CAMERA ID<b>{camera.id}</b></span><span>STATUS<b><i className={`status-led ${camera.state}`} /> {camera.state}</b></span><span>STREAM<b>{camera.state === 'offline' ? (camera.record.status_reason ?? 'No active stream') : [camera.record.resolution ? `${camera.record.resolution.w} × ${camera.record.resolution.h}` : null, camera.record.fps ? `${camera.record.fps} FPS` : null, camera.record.codec].filter(Boolean).join(' · ') || 'Probing…'}</b></span></div><button type="button" className="button-primary" onClick={() => router.push(`/monitor?focus=${encodeURIComponent(camera.id)}`)}><Video size={14} />Open in live wall</button></div>
}

export default function VmsDashboard() {
  const router = useRouter()
  const canManage = useCan('admin')
  const cameraRecords = useCameraStore((state) => state.cameras)
  const camerasLoaded = useCameraStore((state) => state.loaded)
  const camerasError = useCameraStore((state) => state.error)
  const cameras = useMemo(() => cameraRecords.map(toDashboardCamera), [cameraRecords])
  const budget = useWallStore((state) => state.budget)
  const selected = useUi((state) => state.drawerCameraId)
  const set = useUi((state) => state.set)
  const setSelected = (id: string) => set({ drawerCameraId: id })
  const [layout, setLayoutState] = useState(4)
  const [filter, setFilter] = useState('All cameras')
  const [cameraFiltersOpen, setCameraFiltersOpen] = useState(false)
  const filterRef = useDismiss<HTMLDivElement>(cameraFiltersOpen, () => setCameraFiltersOpen(false))
  const selectedCamera = cameras.find((camera) => camera.id === selected)
  useEffect(() => { const stored = Number(localStorage.getItem('sentinel-dashboard-layout')); if ([4, 9, 16].includes(stored)) setLayoutState(stored) }, [])
  useEffect(() => { if (window.location.hash === '#events') document.getElementById('events')?.scrollIntoView({ block: 'start' }) }, [])
  const changeLayout = (count: number) => { setLayoutState(count); localStorage.setItem('sentinel-dashboard-layout', String(count)) }
  const online = cameras.filter((camera) => camera.state === 'online').length
  const degraded = cameras.filter((camera) => camera.state === 'degraded').length
  const wallCameras = useMemo(() => cameras.filter((camera) => filter === 'All cameras' || camera.state === filter).slice(0, layout), [cameras, filter, layout])
  return <div className="dashboard-view">
    <div className="page-heading"><div><div className="eyebrow"><span className="eyebrow-line" />OPERATIONS OVERVIEW <span>·</span> <OrgName /></div><h1>Command center</h1><p>Live operational picture across your sites and camera network.</p></div><div className="heading-actions"><span className="updated-label"><i className="pulse-dot" />Updates automatically</span><button type="button" className="button-secondary" onClick={() => set({ settingsOpen: true })}><SlidersHorizontal size={14} />Customize</button><Link className="button-primary" href="/monitor"><Video size={15} />Open live wall</Link></div></div>
    <div className="kpi-grid"><article className="kpi-card"><div className="kpi-top"><span>CAMERAS ONLINE</span><span className="kpi-icon green"><Camera size={16} /></span></div><div className="kpi-value">{online}<span> / {cameras.length}</span></div><div className="kpi-foot"><span className="positive"><i />{cameras.length ? `${(online / cameras.length * 100).toFixed(1)}%` : '—'}</span><span>{USE_MOCK ? 'network availability' : 'cameras online now'}</span></div><MiniChart values={[52, 60, 48, 68, 56, 72, 62, 84, 70, 78, 66, 90]} color="var(--good)" /></article>
      <article className="kpi-card"><div className="kpi-top"><span>ACTIVE ANALYTICS</span><span className="kpi-icon cyan"><Sparkles size={16} /></span></div><AnalyticsKpi /><MiniChart values={[42, 48, 54, 50, 62, 58, 68, 61, 76, 70, 82, 78]} /></article>
      <article className="kpi-card"><div className="kpi-top"><span>EVENTS (24 H)</span><span className="kpi-icon amber"><AlertTriangle size={16} /></span></div>{USE_MOCK ? <><div className="kpi-value">247<span> events</span></div><div className="kpi-foot"><span className="warning-text">↑ 12.4%</span><span>vs. previous 24 hours</span></div></> : <EventsTodayValue />}<MiniChart values={[74, 66, 78, 58, 62, 52, 64, 46, 58, 38, 52, 30]} color="var(--warning)" /></article>
      <article className="kpi-card"><div className="kpi-top"><span>INFERENCE LATENCY</span><span className="kpi-icon violet"><Activity size={16} /></span></div><InferenceKpi /><MiniChart values={[72, 65, 68, 56, 62, 52, 57, 43, 51, 36, 41, 32]} color="var(--violet)" /></article></div>
    <div className="dashboard-grid"><section className="panel camera-panel"><div className="panel-heading"><div><div className="panel-title-row"><h2>Live camera wall</h2><span className="live-tag"><i />LIVE</span></div><p>Real-time preview · {Math.min(wallCameras.length, budget)} live streams, remaining snapshots</p></div><div className="panel-tools"><div className="camera-filter-control" ref={filterRef}><button className="icon-button-small" type="button" aria-label="Filter cameras" aria-expanded={cameraFiltersOpen} onClick={() => setCameraFiltersOpen((open) => !open)}><Filter size={14} /></button>{cameraFiltersOpen && <div className="camera-filter-menu" role="group" aria-label="Camera status filter">{STATUS_FILTERS.map((option) => <button type="button" key={option} aria-pressed={filter === option} className={filter === option ? 'is-selected' : ''} onClick={() => { setFilter(option); setCameraFiltersOpen(false) }}>{capitalise(option)}</button>)}</div>}</div><div className="segmented" role="group" aria-label="Preview grid">{[4, 9, 16].map((count) => <button type="button" key={count} aria-pressed={layout === count} className={layout === count ? 'selected' : ''} onClick={() => changeLayout(count)}>{count === 4 ? '2×2' : count === 9 ? '3×3' : '4×4'}</button>)}</div><button className="icon-button-small" type="button" aria-label="Open full live wall" title="Open full live wall" onClick={() => router.push('/monitor')}><Maximize2 size={15} /></button></div></div>
      <div className={`camera-grid grid-${layout > 9 ? 16 : layout}`} style={{ '--tile-count': layout } as React.CSSProperties}>
        {!USE_MOCK && cameras.length === 0 && <div className="wall-empty"><Camera size={22} /><b>{!camerasLoaded ? 'Loading cameras…' : camerasError ? 'Camera service unavailable' : 'No cameras registered'}</b><span>{camerasError ?? (canManage ? 'Add RTSP, USB or file cameras in Camera management.' : 'An administrator adds cameras in Camera management.')}</span>{camerasLoaded && !camerasError && canManage && <Link className="button-primary" href="/cameras">Add camera</Link>}</div>}
        {cameras.length > 0 && wallCameras.length === 0 && <div className="wall-empty"><Camera size={22} /><b>No {filter} cameras</b><span>Every camera is in another state right now.</span><button type="button" className="button-secondary" onClick={() => setFilter('All cameras')}>Show all cameras</button></div>}
        {wallCameras.map((camera, index) => <button type="button" className={`camera-tile ${selected === camera.id ? 'tile-selected' : ''}`} key={camera.id} onClick={() => setSelected(camera.id)} aria-label={`Open ${camera.name}`}><CameraView camera={camera} index={index} live={index < budget} />{USE_MOCK && index >= budget && <span className="snapshot-tag">SNAPSHOT</span>}<div className="tile-meta"><div className="tile-camera-name"><span className={`status-led ${camera.state}`} />{camera.name}</div><div className="tile-camera-id">{camera.id}<span>{camera.objects > 0 && <><i className="object-dot" />{camera.objects} OBJECTS</>}</span></div></div></button>)}</div>
      <div className="panel-footer"><span><i className="status-led online" />{online} online <i className="status-led degraded" />{degraded} degraded <i className="status-led offline" />{cameras.length - online - degraded} offline</span><Link href="/monitor">View all {cameras.length} cameras <ChevronRight size={13} /></Link></div></section>
      <div className="right-rail"><section className="panel event-panel" id="events"><div className="panel-heading compact-heading"><div><h2>Recent events</h2><p>Priority alerts from across your sites</p></div><Link className="text-button" href="/reports">View all <ChevronRight size={13} /></Link></div>{USE_MOCK ? <div className="event-list">{DEMO_EVENTS.map((event) => <button type="button" className="event-item" key={event.title} onClick={() => setSelected(event.camera.split(' ')[0])}><span className={`event-severity ${event.severity}`}><AlertTriangle size={14} /></span><span className="event-copy"><b>{event.title}</b><small>{event.camera}</small><em>{event.kind}</em></span><time>{event.time}</time></button>)}</div> : <RecentEventsList onSelect={setSelected} onOpen={(event) => router.push(sessionHref(event.session_id))} />}<div className="event-footer"><span><i className="status-led online" />{USE_MOCK ? 'All event streams operational' : 'Live event stream'}</span><Link href="/reports">Open event history <ChevronRight size={12} /></Link></div></section>
        <HealthPanel />
      </div>
    </div>
    <ActivityChart />
    {selectedCamera && <CameraDrawer camera={selectedCamera} />}
  </div>
}
