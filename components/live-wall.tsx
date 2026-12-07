'use client'

import { useEvidence } from '@/lib/stores/evidence-store'
import { BrandLogo } from '@/components/brand-logo'
import { sessionHref } from '@/lib/routes'
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, memo, type CSSProperties } from 'react'
import dynamic from 'next/dynamic'
import Link from 'next/link'
import { useRouter, useSearchParams } from 'next/navigation'
import { dialogOpen, isTypingTarget, useDismiss } from '@/components/ui/use-dismiss'
import { useCan } from '@/lib/services/auth'
import { useQuery } from '@tanstack/react-query'
import { analyticsService, eventService, eventTitle, snapshotUrl } from '@/lib/services/analytics'
import { statusText } from '@/lib/analytics/status'
import { Activity, Bookmark, Camera as CameraIcon, Check, ChevronLeft, ChevronRight, CircleHelp, Clock3, Expand, Maximize2, MoreHorizontal, Pause, Play, Plus, Search, SlidersHorizontal, Sparkles, Video, X, ZoomIn, ZoomOut, RotateCcw } from 'lucide-react'
import { type Camera, type CameraStatus } from '@/lib/mock/cameras'
import { useCameraStore } from '@/lib/stores/camera-store'
import { playerPool, type PoolPriority } from '@/lib/video/playerPool'
import { useWallStore, type CustomLayout, type GridRegion, type WallLayout } from '@/lib/stores/wall-store'
import { effectiveGroupIds, useGroupStore } from '@/lib/stores/group-store'
import SavedViewsPanel from '@/components/monitor/SavedViewsPanel'
import { CameraPlayer } from '@/components/video/CameraPlayer'
import type { WhepMetrics } from '@/lib/video/whepClient'
import { RealtimeIndicator, SystemStatusLabel } from '@/components/system/system-widgets'
import './live-wall.css'
import { apiFetch } from '@/lib/services/auth'
import { eventStamp } from '@/lib/events/stamp'

const CustomLayoutBuilder = dynamic(() => import('@/components/monitor/CustomLayoutBuilder'), { ssr: false })

const layoutOptions: { id: WallLayout; label: string; count: number; icon: string }[] = [
  { id: '1x1', label: '1 × 1', count: 1, icon: '□' }, { id: '2x2', label: '2 × 2', count: 4, icon: '▦' }, { id: '3x3', label: '3 × 3', count: 9, icon: '▦' },
  { id: '4x4', label: '4 × 4', count: 16, icon: '▦' }, { id: '5x5', label: '5 × 5', count: 25, icon: '▦' }, { id: '6x6', label: '6 × 6', count: 36, icon: '▦' },
  { id: '8x8', label: '8 × 8', count: 64, icon: '▦' }, { id: '10x10', label: '10 × 10', count: 100, icon: '▦' }, { id: 'hero-1-5', label: 'Hero + 5', count: 6, icon: '▧' },
  { id: 'hero-1-7', label: 'Hero + 7', count: 8, icon: '▧' }, { id: 'hero-2-8', label: 'Hero + 8', count: 10, icon: '▧' }, { id: 'hero-1-12', label: 'Hero + 12', count: 13, icon: '▧' },
]
const statusFilters = ['all', 'online', 'degraded', 'offline'] as const
const statusLabel: Record<CameraStatus, string> = { online: 'Online', degraded: 'Degraded', offline: 'Offline', connecting: 'Connecting' }

function getGridRegions(layout: CustomLayout): GridRegion[] {
  const regions: GridRegion[] = [...layout.mergedRegions]
  for (let row = 0; row < layout.rows; row += 1) {
    for (let column = 0; column < layout.columns; column += 1) {
      if (!layout.mergedRegions.some((region) => row >= region.row && row < region.row + region.rowSpan && column >= region.column && column < region.column + region.columnSpan)) {
        regions.push({ row, column, rowSpan: 1, columnSpan: 1 })
      }
    }
  }
  return regions.sort((a, b) => a.row - b.row || a.column - b.column)
}

function regionStyle(region?: GridRegion): CSSProperties | undefined {
  return region ? { gridRow: `${region.row + 1} / span ${region.rowSpan}`, gridColumn: `${region.column + 1} / span ${region.columnSpan}` } : undefined
}

function usePoolSnapshot() {
  return useSyncExternalStore(playerPool.subscribe, playerPool.getSnapshot, playerPool.getSnapshot)
}

interface CameraTileProps {
  camera: Camera
  index: number
  onFocus: (camera: Camera) => void
  onReorder: (draggedId: string, targetId: string) => void
  onToast: (message: string) => void
  onContextMenu: (camera: Camera, x: number, y: number) => void
  onToggleSelected: (cameraId: string) => void
  groupName: string
  selecting: boolean
  selected: boolean
  paused: boolean
  style?: CSSProperties
}

const CameraTile = memo(function CameraTile({ camera, index, onFocus, onReorder, onToast, onContextMenu, onToggleSelected, groupName, selecting, selected, paused, style }: CameraTileProps) {
  const tileRef = useRef<HTMLElement>(null)
  const [visible, setVisible] = useState(false)
  const [hovered, setHovered] = useState(false)
  const [pooled, setPooled] = useState(false)          // the pool knows this tile is visible, so `live` is a real answer
  const liveIds = usePoolSnapshot()
  const live = liveIds.has(camera.id)
  const offline = camera.status === 'offline'
  const [metrics, setMetrics] = useState<WhepMetrics | null>(null) // updated every 2 s by the WHEP client

  useEffect(() => {
    const element = tileRef.current
    if (!element) return
    const observer = new IntersectionObserver(([entry]) => setVisible(entry.isIntersecting), { threshold: 0.08, rootMargin: '100px' })
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const priority: PoolPriority = { visible, onCurrentPage: !paused, focused: false, hovered, area: 1, order: index }
    const unregister = playerPool.register(camera.id, priority)
    return unregister
  }, [camera.id, index, paused])
  useEffect(() => {
    playerPool.update(camera.id, { visible, onCurrentPage: !paused, focused: false, hovered, area: 1, order: index })
    setPooled(visible)                                 // batched with the pool's answer: no throw-away snapshot request
  }, [camera.id, visible, hovered, index, paused])

  return <article ref={tileRef} style={style} className={`wall-tile${offline ? ' is-offline' : ''}${selected ? ' is-selected' : ''}`} onContextMenu={(event) => { event.preventDefault(); onContextMenu(camera, event.clientX, event.clientY) }} onMouseEnter={() => setHovered(true)} onMouseLeave={() => setHovered(false)} draggable={!selecting} onDragStart={(event) => { event.dataTransfer.setData('text/plain', camera.id); event.dataTransfer.effectAllowed = 'move' }} onDragOver={(event) => event.preventDefault()} onDrop={(event) => { event.preventDefault(); const id = event.dataTransfer.getData('text/plain'); if (id && id !== camera.id) onReorder(id, camera.id) }}>
    {selecting && <button className={`tile-selection${selected ? ' is-checked' : ''}`} aria-label={`${selected ? 'Deselect' : 'Select'} ${camera.name}`} aria-pressed={selected} onClick={() => onToggleSelected(camera.id)}>{selected && <Check />}</button>}
    <button className="tile-video" aria-label={selecting ? `Select ${camera.name}` : `Focus ${camera.name}`} onClick={() => selecting ? onToggleSelected(camera.id) : onFocus(camera)}>
      {live && !offline ? <CameraPlayer camera={camera} quality="tile" mode="live" onMetrics={setMetrics} /> : visible && pooled && !offline ? <CameraPlayer camera={camera} quality="tile" mode="snapshot" /> : <div className={`tile-idle${offline ? ' idle-offline' : ''}`}><Video /><span>{offline ? 'NO SIGNAL' : 'OFF SCREEN'}</span></div>}
      {!offline && <i className={`tile-live-dot${live ? '' : ' is-snapshot'}`} aria-label={live ? 'Live stream' : 'Snapshot'} />}
      {!offline && <span className="tile-quality">{live ? (camera.has_substream ? 'SUB' : 'MAIN') : 'SNAPSHOT'}</span>}
      {live && !offline && metrics && <span className="tile-time" title={`${metrics.width}×${metrics.height} · ${metrics.bitrateKbps} kb/s · lost ${metrics.packetsLost} · jitter ${metrics.jitterMs} ms`}>{metrics.fps.toFixed(0)} fps · {metrics.bitrateKbps >= 1000 ? `${(metrics.bitrateKbps / 1000).toFixed(1)} Mb/s` : `${metrics.bitrateKbps} kb/s`}</span>}
      <span className="tile-badges">{camera.analytics.mode === 'displayed' && <i className="tile-analytics">AI</i>}{camera.status === 'degraded' && <i className="tile-warn">!</i>}</span>
      <span className="tile-overlay" />
    </button>
    <div className="tile-meta"><div className="tile-name-wrap"><span className={`tile-state state-${camera.status}`} /><div><b title={camera.name}>{camera.name}</b><small>{camera.id} <span>·</span> {groupName}</small></div></div><div className="tile-actions"><button title="Focus camera" aria-label={`Focus ${camera.name}`} onClick={() => onFocus(camera)}><Maximize2 /></button><button title="More camera actions" aria-label={`More actions for ${camera.name}`} onClick={(event) => { const bounds = event.currentTarget.getBoundingClientRect(); onContextMenu(camera, bounds.left, bounds.bottom) }}><MoreHorizontal /></button></div></div>
  </article>
})

function FocusEvents({ cameraId }: { cameraId: string }) {
  const { data, isLoading } = useQuery({ queryKey: ['focus-events', cameraId], queryFn: () => eventService.list({ camera_id: [cameraId], limit: 12 }), refetchInterval: 15_000 })
  if (isLoading) return <div className="focus-empty"><Activity /><b>Loading events…</b></div>
  if (!data?.length) return <div className="focus-empty"><Activity /><b>No events yet</b><span>Events from analytics on {cameraId} appear here.</span></div>
  return <ul className="focus-events">{data.map((e) => <li key={e.id} className={`sev-${e.severity}`}>
    {e.snapshot_url ? <button type="button" className="focus-ev-snap" onClick={() => useEvidence.getState().open(e.id)} title="Open evidence (clip)"><img src={e.snapshot_url} alt="" loading="lazy" /></button> : <span className="focus-noimg" />}
    <span><b>{eventTitle(e.type)}</b><small><time dateTime={e.ts}>{eventStamp(e)}</time> · {e.severity}{e.status !== 'new' ? ` · ${e.status}` : ''}</small></span>
  </li>)}</ul>
}

function FocusAnalytics({ camera }: { camera: Camera }) {
  const sid = camera.analytics.session_id
  const { data } = useQuery({ queryKey: ['session', sid], queryFn: () => analyticsService.get(sid as string), enabled: !!sid, refetchInterval: 5_000 })
  if (!sid) return <div className="focus-empty"><Sparkles /><b>No analytics running</b><span>Start one from New analysis.</span><Link className="focus-link" href={`/analytics/new?cameraIds=${encodeURIComponent(camera.id)}`}>New analysis</Link></div>
  const cam = data?.cameras.find((c) => c.camera_id === camera.id)
  const status = data ? statusText(data.algorithm_id, cam?.summary as never) : null
  return <div className="focus-details">
    <div><small>ALGORITHM</small><b>{data?.name ?? camera.analytics.algorithm}</b></div>
    <div><small>SESSION</small><b>{data?.status ?? '…'}</b></div>
    <div><small>ANALYSIS RATE</small><b>{cam ? `${cam.effective_fps.toFixed(1)} fps` : '—'}</b></div>
    <div><small>EVENTS</small><b>{cam?.events_count ?? 0}</b></div>
    {status && <div className="focus-wide"><small>STATUS</small><b>{status}</b></div>}
    <div className="focus-wide"><Link className="focus-link" href={sessionHref(sid)}>Open session</Link></div>
  </div>
}

const MAX_ZOOM = 6

function FocusModal({ camera, cameras, onFocus, onClose, onToast }: { camera: Camera; cameras: Camera[]; onFocus: (camera: Camera) => void; onClose: () => void; onToast: (message: string) => void }) {
  const [tab, setTab] = useState('Details')
  const [view, setView] = useState({ zoom: 1, x: 0, y: 0 })            // digital zoom; x/y = pan offset in px
  const [hd, setHd] = useState(true)
  const playerRef = useRef<HTMLDivElement>(null)
  const drag = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null)
  const focusId = `focus-${camera.id}`
  const currentIndex = cameras.findIndex((item) => item.id === camera.id)
  const nearbyCameras = cameras.slice(Math.max(0, currentIndex - 4), Math.min(cameras.length, currentIndex + 5))
  const liveIds = usePoolSnapshot()
  const focusIsLive = liveIds.has(focusId)
  useEffect(() => playerPool.register(focusId, { visible: camera.status !== 'offline', onCurrentPage: true, focused: true, hovered: true, area: 4, order: -1 }), [camera.status, focusId])
  useEffect(() => { setView({ zoom: 1, x: 0, y: 0 }) }, [camera.id])
  // keep the zoomed picture covering the frame: pan is clamped to the overflow
  const clampView = useCallback((v: { zoom: number; x: number; y: number }) => {
    const el = playerRef.current
    const zoom = Math.min(MAX_ZOOM, Math.max(1, v.zoom))
    if (!el || zoom === 1) return { zoom, x: 0, y: 0 }
    const mx = (el.clientWidth * (zoom - 1)) / 2
    const my = (el.clientHeight * (zoom - 1)) / 2
    return { zoom, x: Math.min(mx, Math.max(-mx, v.x)), y: Math.min(my, Math.max(-my, v.y)) }
  }, [])
  // zoom about a point (cx, cy relative to the player centre) so that point stays under the cursor
  const zoomAt = useCallback((factor: number, cx = 0, cy = 0) => setView((v) => {
    const zoom = Math.min(MAX_ZOOM, Math.max(1, v.zoom * factor))
    const k = zoom / v.zoom
    return clampView({ zoom, x: cx - (cx - v.x) * k, y: cy - (cy - v.y) * k })
  }), [clampView])
  const fromCentre = (e: { clientX: number; clientY: number }) => {
    const r = playerRef.current!.getBoundingClientRect()
    return [e.clientX - r.left - r.width / 2, e.clientY - r.top - r.height / 2] as const
  }
  useEffect(() => {
    const el = playerRef.current
    if (!el) return
    const onWheel = (e: WheelEvent) => { e.preventDefault(); const [cx, cy] = fromCentre(e); zoomAt(e.deltaY < 0 ? 1.2 : 1 / 1.2, cx, cy) }
    el.addEventListener('wheel', onWheel, { passive: false })              // passive:false so the page does not scroll
    return () => el.removeEventListener('wheel', onWheel)
  }, [zoomAt])
  const step = useCallback((d: number) => { const next = cameras[currentIndex + d]; if (next) onFocus(next) }, [cameras, currentIndex, onFocus])
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (isTypingTarget(event.target) || event.ctrlKey || event.metaKey || dialogOpen()) return
      if (event.key === 'Escape') onClose()
      else if (event.key === 'ArrowRight') step(1)
      else if (event.key === 'ArrowLeft') step(-1)
      else if (event.key === '+' || event.key === '=') zoomAt(1.25)
      else if (event.key === '-') zoomAt(1 / 1.25)
      else if (event.key === '0') setView({ zoom: 1, x: 0, y: 0 })
      else return
      event.stopPropagation()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [onClose, step, zoomAt])
  const snapshot = async () => {
    try {
      const r = await apiFetch(snapshotUrl(camera.id), { cache: 'no-store' })
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      const url = URL.createObjectURL(await r.blob())
      const a = document.createElement('a')
      a.href = url
      a.download = `${camera.id}_${new Date().toISOString().replace(/[:.]/g, '-')}.jpg`
      a.click()
      URL.revokeObjectURL(url)
      onToast(`Snapshot of ${camera.id} saved`)
    } catch (e) {
      onToast(`Snapshot failed: ${e instanceof Error ? e.message : e}`)
    }
  }
  const fullscreen = () => { const el = playerRef.current; if (!el) return; if (document.fullscreenElement) void document.exitFullscreen(); else void el.requestFullscreen?.() }
  const streamCamera = hd ? camera : { ...camera, stream: { ...camera.stream, whep_url_main: camera.stream.whep_url_sub ?? camera.stream.whep_url_main } }
  return <div className="focus-backdrop" role="presentation" onClick={onClose}><section className="focus-modal" role="dialog" aria-modal="true" aria-label={`${camera.name} live focus`} onClick={(event) => event.stopPropagation()}>
    <header className="focus-head"><div><span className="focus-breadcrumb">LIVE MONITOR <ChevronRight /> {camera.group.toUpperCase()}</span><h2>{camera.name}</h2></div><div className="focus-actions">
      <button title="Previous camera (←)" aria-label="Previous camera" disabled={currentIndex <= 0} onClick={() => step(-1)}><ChevronLeft /></button>
      <button title="Next camera (→)" aria-label="Next camera" disabled={currentIndex >= cameras.length - 1} onClick={() => step(1)}><ChevronRight /></button>
      <button title="Close (Esc)" aria-label="Close focus" onClick={onClose}><X /></button></div></header>
    <div ref={playerRef} className={`focus-player${view.zoom > 1 ? ' is-zoomed' : ''}`}
      onDoubleClick={(e) => { const [cx, cy] = fromCentre(e); if (view.zoom > 1) setView({ zoom: 1, x: 0, y: 0 }); else zoomAt(2.5, cx, cy) }}
      onPointerDown={(e) => { if (view.zoom > 1) { drag.current = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y }; e.currentTarget.setPointerCapture(e.pointerId) } }}
      onPointerMove={(e) => { const d = drag.current; if (d) setView((v) => clampView({ ...v, x: d.vx + e.clientX - d.x, y: d.vy + e.clientY - d.y })) }}
      onPointerUp={() => { drag.current = null }}>
      <div className="focus-video-transform" style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.zoom})` }}>
        <CameraPlayer camera={streamCamera} quality="focus" mode={focusIsLive ? 'live' : 'snapshot'} overlay={<span className="focus-stream-pill"><i /> {focusIsLive ? `LIVE · ${hd ? 'HD' : 'SD'}` : 'SNAPSHOT'}</span>} />
      </div>
    </div>
    <div className="focus-camera-controls">
      <div className="focus-zoom-group" role="group" aria-label="Zoom">
        <button aria-label="Zoom out" title="Zoom out (−)" disabled={view.zoom <= 1} onClick={() => zoomAt(1 / 1.5)}><ZoomOut /></button>
        <output aria-live="polite">{view.zoom.toFixed(1)}×</output>
        <button aria-label="Zoom in" title="Zoom in (+) · wheel or double-click on the picture" disabled={view.zoom >= MAX_ZOOM} onClick={() => zoomAt(1.5)}><ZoomIn /></button>
        <button aria-label="Reset zoom" title="Reset (0)" disabled={view.zoom === 1} onClick={() => setView({ zoom: 1, x: 0, y: 0 })}><RotateCcw /></button>
      </div>
      <div className="focus-seg" role="group" aria-label="Stream quality">
        <button className={hd ? 'is-active' : ''} aria-pressed={hd} onClick={() => setHd(true)}>HD</button>
        <button className={!hd ? 'is-active' : ''} aria-pressed={!hd} onClick={() => setHd(false)} disabled={!camera.has_substream} title={camera.has_substream ? 'Lower-bandwidth sub-stream' : 'This camera has no sub-stream'}>SD</button>
      </div>
      <button className="focus-tool" onClick={() => void snapshot()} title="Download a JPEG of the current picture"><CameraIcon />Snapshot</button>
      <button className="focus-tool" onClick={fullscreen} title="Full screen"><Maximize2 />Full screen</button>
      <span className="focus-hint">{view.zoom > 1 ? 'Drag to move · double-click to reset' : 'Wheel or double-click to zoom'}</span>
    </div>
    <div className="focus-filmstrip" role="group" aria-label="Nearby camera feeds">{nearbyCameras.map((item) => <button key={item.id} className={item.id === camera.id ? 'is-current' : ''} aria-pressed={item.id === camera.id} onClick={() => onFocus(item)}><span className="focus-filmstrip-thumb"><CameraPlayer camera={item} quality="tile" mode="snapshot" /></span><span><b>{item.name}</b><small>{item.id} · {item.area}</small></span></button>)}</div>
    <div className="focus-info"><div className="focus-tabs" role="tablist">{['Details', 'Events', 'Analytics'].map((name) => <button key={name} role="tab" aria-selected={tab === name} className={tab === name ? 'selected' : ''} onClick={() => setTab(name)}>{name}</button>)}</div>
      {tab === 'Details' && <div className="focus-details"><div><small>CAMERA ID</small><b>{camera.id}</b></div><div><small>STATUS</small><b><i className={`tile-state state-${camera.status}`} />{statusLabel[camera.status]}</b></div><div><small>RESOLUTION</small><b>{camera.resolution ? `${camera.resolution.w} × ${camera.resolution.h}` : 'Unavailable'}</b></div><div><small>FRAME RATE</small><b>{camera.fps ?? '—'} FPS</b></div><div><small>CODEC</small><b>{camera.codec ?? '—'}</b></div><div><small>GROUP</small><b>{camera.group}</b></div><div><small>SOURCE</small><b>{camera.source_type.toUpperCase()}</b></div><div><small>AREA</small><b>{camera.area || '—'}</b></div></div>}
      {tab === 'Events' && <FocusEvents cameraId={camera.id} />}
      {tab === 'Analytics' && <FocusAnalytics camera={camera} />}
    </div>
  </section></div>
}

/** Its own component: the one-second tick must not re-render the wall. */
function WallClock() {
  const [time, setTime] = useState<Date | null>(null)                  // set after mount: avoids SSR/client clock mismatch
  useEffect(() => {
    setTime(new Date())
    const timer = window.setInterval(() => setTime(new Date()), 1000)
    return () => window.clearInterval(timer)
  }, [])
  return <>{time ? time.toLocaleTimeString([], { hour12: false }) : '--:--:--'}</>
}

export default function LiveWall() {
  const router = useRouter()
  const canManage = useCan('admin')
  const canAnalyse = useCan('operator')
  const camerasLoaded = useCameraStore((state) => state.loaded)
  const camerasError = useCameraStore((state) => state.error)
  const applyDefaultView = useWallStore((state) => state.applyDefaultView)
  const cameras = useCameraStore((state) => state.cameras)
  const filterList = useMemo(() => [
    { id: 'all', label: 'All cameras', count: cameras.length },
    { id: 'online', label: 'Online', count: cameras.filter((camera) => camera.status === 'online').length },
    { id: 'degraded', label: 'Degraded', count: cameras.filter((camera) => camera.status === 'degraded').length },
    { id: 'offline', label: 'Offline', count: cameras.filter((camera) => camera.status === 'offline').length },
  ], [cameras])
  const layout = useWallStore((state) => state.layout)
  const page = useWallStore((state) => state.page)
  const budget = useWallStore((state) => state.budget)
  const filter = useWallStore((state) => state.filter)
  const query = useWallStore((state) => state.query)
  const group = useWallStore((state) => state.group)
  const sourceType = useWallStore((state) => state.sourceType)
  const analyticsOnly = useWallStore((state) => state.analyticsOnly)
  const order = useWallStore((state) => state.order)
  const savedViews = useWallStore((state) => state.savedViews)
  const customLayouts = useWallStore((state) => state.customLayouts)
  const setLayout = useWallStore((state) => state.setLayout)
  const saveCustomLayout = useWallStore((state) => state.saveCustomLayout)
  const removeCustomLayout = useWallStore((state) => state.removeCustomLayout)
  const renameView = useWallStore((state) => state.renameView)
  const togglePinnedView = useWallStore((state) => state.togglePinnedView)
  const setDefaultView = useWallStore((state) => state.setDefaultView)
  const setPage = useWallStore((state) => state.setPage)
  const setBudget = useWallStore((state) => state.setBudget)
  const setFilter = useWallStore((state) => state.setFilter)
  const setQuery = useWallStore((state) => state.setQuery)
  const setGroup = useWallStore((state) => state.setGroup)
  const setSourceType = useWallStore((state) => state.setSourceType)
  const setAnalyticsOnly = useWallStore((state) => state.setAnalyticsOnly)
  const setOrder = useWallStore((state) => state.setOrder)
  const saveView = useWallStore((state) => state.saveView)
  const loadView = useWallStore((state) => state.loadView)
  const removeView = useWallStore((state) => state.removeView)
  const [showLayoutBuilder, setShowLayoutBuilder] = useState(false)
  const focusId = useSearchParams().get('focus')                       // the URL is the source of truth (Back/Forward, deep links)
  const focus = useMemo(() => (focusId ? cameras.find((camera) => camera.id === focusId) ?? null : null), [cameras, focusId])
  const [kiosk, setKiosk] = useState(false)
  const [paused, setPaused] = useState(false)
  const [viewName, setViewName] = useState('')
  const [saving, setSaving] = useState(false)
  const [toast, setToast] = useState('')
  const [showBudget, setShowBudget] = useState(false)
  const budgetRef = useDismiss<HTMLDivElement>(showBudget, () => setShowBudget(false))
  const pushedFocus = useRef(false)
  const [selecting, setSelecting] = useState(false)
  const [selectedCameraIds, setSelectedCameraIds] = useState<Set<string>>(() => new Set())
  const [contextMenu, setContextMenu] = useState<{ camera: Camera; x: number; y: number } | null>(null)
  const [tourStep, setTourStep] = useState(-1)
  const searchRef = useRef<HTMLInputElement>(null)
  const liveIds = usePoolSnapshot()
  const activeCustomLayout = customLayouts.find((item) => layout === `custom:${item.id}`)
  const customRegions = useMemo(() => activeCustomLayout ? getGridRegions(activeCustomLayout) : [], [activeCustomLayout])
  const current = layoutOptions.find((option) => option.id === layout) ?? (activeCustomLayout ? { id: layout, label: activeCustomLayout.name, count: customRegions.length, icon: '▦' } : layoutOptions[3])
  const allLayoutOptions = [...layoutOptions, ...customLayouts.map((item) => ({ id: `custom:${item.id}` as WallLayout, label: item.name, count: getGridRegions(item).length, icon: '▦' }))]
  const pageRegions = useMemo(() => activeCustomLayout ? customRegions.slice(page * current.count, (page + 1) * current.count) : [], [activeCustomLayout, current.count, customRegions, page])
  const pageStyles = useMemo(() => pageRegions.map(regionStyle), [pageRegions])
  const cameraGroups = useGroupStore((state) => state.groups)
  const groupAssignments = useGroupStore((state) => state.assignments)
  const groupNames = useMemo(() => Object.fromEntries(cameraGroups.map((item) => [item.id, item.name])), [cameraGroups])
  // Local group assignment first, else the camera's own group from the backend registry.
  const namesFor = useCallback((camera: Camera) => effectiveGroupIds(camera, groupAssignments, cameraGroups).map((id) => groupNames[id]).filter(Boolean), [cameraGroups, groupAssignments, groupNames])
  const filteredCameras = useMemo(() => {
    const search = query.trim().toLowerCase()
    return cameras.filter((camera) => {
      const matchesStatus = filter === 'all' || camera.status === filter
      const names = namesFor(camera)
      const cameraGroupName = names.join(', ') || 'Unassigned'
      const matchesGroup = group === 'all' || names.includes(group) || (group === 'Unassigned' && !names.length)
      const matchesSource = sourceType === 'all' || camera.source_type === sourceType
      const matchesAnalytics = !analyticsOnly || camera.analytics.mode !== 'none'
      const matchesSearch = !search || `${camera.name} ${camera.id} ${camera.area} ${cameraGroupName} ${camera.tags.join(' ')}`.toLowerCase().includes(search)
      return matchesStatus && matchesGroup && matchesSource && matchesAnalytics && matchesSearch
    }).sort((a, b) => {
      const ai = order.indexOf(a.id)
      const bi = order.indexOf(b.id)
      return (ai < 0 ? Number.MAX_SAFE_INTEGER : ai) - (bi < 0 ? Number.MAX_SAFE_INTEGER : bi) || a.id.localeCompare(b.id)
    })
  }, [analyticsOnly, cameras, filter, group, namesFor, order, query, sourceType])
  const pageCount = Math.max(1, Math.ceil(filteredCameras.length / current.count))
  const pageCameras = filteredCameras.slice(page * current.count, (page + 1) * current.count)
  const activeTiles = [...liveIds].filter((id) => pageCameras.some((camera) => camera.id === id)).length
  const groups = useMemo(() => ['all', ...cameraGroups.map((item) => item.name), ...(cameras.some((camera) => !namesFor(camera).length) ? ['Unassigned'] : [])], [cameraGroups, cameras, namesFor])
  const notify = useCallback((message: string) => setToast(message), [])
  const toggleSelected = useCallback((cameraId: string) => setSelectedCameraIds((currentIds) => {
    const next = new Set(currentIds)
    if (next.has(cameraId)) next.delete(cameraId)
    else next.add(cameraId)
    return next
  }), [])
  const openContextMenu = useCallback((camera: Camera, x: number, y: number) => {
    setContextMenu({ camera, x: Math.max(8, Math.min(x, window.innerWidth - 240)), y: Math.max(8, Math.min(y, window.innerHeight - 280)) })
  }, [])
  // Shallow URL updates (native history API, which useSearchParams follows): no route navigation, so a camera-list
  // refresh can never race the focus view closed. Closing steps back when we opened it, so Back never lands on a stale view.
  const openFocus = useCallback((camera: Camera) => {
    pushedFocus.current = true
    window.history.pushState(null, '', `?focus=${encodeURIComponent(camera.id)}`)
  }, [])
  const changeFocus = useCallback((camera: Camera) => {
    window.history.replaceState(null, '', `?focus=${encodeURIComponent(camera.id)}`)
  }, [])
  const clearFocus = useCallback(() => {
    if (pushedFocus.current) { pushedFocus.current = false; window.history.back() }
    else window.history.replaceState(null, '', window.location.pathname)
  }, [])
  useEffect(() => { if (!focusId) pushedFocus.current = false }, [focusId])

  useEffect(() => { playerPool.setBudget(budget) }, [budget])
  useEffect(() => { applyDefaultView() }, [applyDefaultView])
  useEffect(() => { if (camerasLoaded && page >= pageCount) setPage(Math.max(0, pageCount - 1)) }, [camerasLoaded, page, pageCount, setPage])
  useEffect(() => {
    if (!toast) return
    const timer = window.setTimeout(() => setToast(''), 2600)
    return () => window.clearTimeout(timer)
  }, [toast])
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (dialogOpen() || showLayoutBuilder) return
      const editing = isTypingTarget(event.target)
      if ((event.metaKey || event.ctrlKey || event.altKey) && !((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k')) return
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        searchRef.current?.focus()
        return
      }
      if (event.key === 'Escape') {
        if (contextMenu) setContextMenu(null)
        if (tourStep >= 0) setTourStep(-1)
        if (focus) clearFocus()
        if (kiosk) { setKiosk(false); if (document.fullscreenElement) void document.exitFullscreen() }
      }
      if (!editing && event.key.toLowerCase() === 'w' && !event.metaKey && !event.ctrlKey) {
        event.preventDefault()
        if (kiosk) { setKiosk(false); if (document.fullscreenElement) void document.exitFullscreen() }
        else { setKiosk(true); void document.documentElement.requestFullscreen?.().catch(() => undefined) }
      }
      if (!editing && !focus && event.key === 'ArrowRight') setPage(Math.min(page + 1, pageCount - 1))
      if (!editing && !focus && event.key === 'ArrowLeft') setPage(Math.max(0, page - 1))
      if (!editing && event.key === '?' && tourStep < 0) setTourStep(0)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [clearFocus, contextMenu, focus, kiosk, page, pageCount, setPage, showLayoutBuilder, tourStep])

  const handleReorder = useCallback((draggedId: string, targetId: string) => {
    const next = [...filteredCameras.map((camera) => camera.id)]
    const source = next.indexOf(draggedId)
    const target = next.indexOf(targetId)
    if (source < 0 || target < 0) return
    next.splice(target, 0, ...next.splice(source, 1))
    setOrder(next)
  }, [filteredCameras, setOrder])

  const saveCurrentView = () => {
    const name = viewName.trim()
    if (!name) return
    saveView({ id: `view-${Date.now()}`, name, layout, filter, query, group, sourceType, analyticsOnly, cameraIds: filteredCameras.map((camera) => camera.id), isDefault: false })
    setViewName('')
    setSaving(false)
    notify(`Saved “${name}”`)
  }

  // Leaving browser fullscreen (Esc) also leaves kiosk mode.
  useEffect(() => {
    const onChange = () => { if (!document.fullscreenElement) setKiosk(false) }
    document.addEventListener('fullscreenchange', onChange)
    return () => document.removeEventListener('fullscreenchange', onChange)
  }, [])

  const enterKiosk = async () => {
    if (!kiosk) { try { await document.documentElement.requestFullscreen() } catch { /* Kiosk layout remains available without fullscreen permission. */ } }
    else if (document.fullscreenElement) await document.exitFullscreen()
    setKiosk((value) => !value)
  }

  return <div className={`live-wall${kiosk ? ' wall-kiosk' : ''}`}>
    <header className="wall-topbar">
      {kiosk && <><span className="wall-brand"><BrandLogo size={19} /><b>Visio-IT VMS</b></span><div className="wall-top-divider" /></>}
      <h1 className="wall-page-title">Live monitor</h1>
      <div className="wall-top-right">
        <span className="wall-live-pill"><i /> LIVE</span>
        <span className="wall-clock"><Clock3 /><WallClock /></span>
        <SystemStatusLabel className="wall-operator" />
      </div>
    </header>
    <section className="wall-toolstrip" aria-label="Monitor filters and layout controls">
      <div className="wall-toolstrip-actions">
        <button className={`wall-button ghost${selecting ? ' selected' : ''}`} title="Select cameras" aria-label="Select cameras" aria-pressed={selecting} onClick={() => { setSelecting((value) => !value); setSelectedCameraIds(new Set()) }}><Check /><span>Select</span></button>
        <button className="wall-button ghost" title="Save view" aria-label="Save view" onClick={() => setSaving((value) => !value)}><Bookmark /><span>Save view</span></button>
        <SavedViewsPanel views={savedViews} onLoad={loadView} onRename={renameView} onDelete={removeView} onPin={togglePinnedView} onDefault={setDefaultView} />
        <button className="wall-button ghost" title="Layout builder" aria-label="Layout builder" onClick={() => setShowLayoutBuilder(true)}><Plus /><span>Layout</span></button>
        <div className="wall-setup" ref={budgetRef}>
          <button className="wall-button primary" title="Wall setup" aria-label="Wall setup" aria-expanded={showBudget} onClick={() => setShowBudget((value) => !value)}><SlidersHorizontal /><span>Wall setup</span></button>
          {showBudget && <div className="wall-setup-panel" role="dialog" aria-label="Wall setup">
            <label htmlFor="wall-budget">Live stream budget <output>{Math.min(25, budget)}</output></label>
            <input id="wall-budget" type="range" min={1} max={25} value={Math.min(25, budget)} onChange={(event) => setBudget(Number(event.target.value))} />
            <p>Tiles beyond the budget show refreshed snapshots. Lower it on a slow computer or network.</p>
          </div>}
        </div>
      </div>
      <div className="wall-control-group">
        <div className="wall-search"><Search /><input ref={searchRef} aria-label="Search cameras" placeholder="Search cameras…" value={query} onChange={(event) => setQuery(event.target.value)} /><kbd>⌘ K</kbd></div>
        <select className="wall-filter-select" aria-label="Filter camera group" value={group} onChange={(event) => setGroup(event.target.value)}><option value="all">All groups</option>{groups.slice(1).map((name) => <option key={name}>{name}</option>)}</select>
        <select className="wall-filter-select wall-source-filter" aria-label="Filter by camera source" value={sourceType} onChange={(event) => setSourceType(event.target.value)}><option value="all">All sources</option><option value="rtsp">RTSP</option><option value="usb">USB</option><option value="file">File</option></select>
        <label className={`wall-analytics-filter${analyticsOnly ? ' is-selected' : ''}`}><input type="checkbox" checked={analyticsOnly} onChange={(event) => setAnalyticsOnly(event.target.checked)} />AI enabled</label>
      </div>
      <div className="wall-status-filters" aria-label="Camera status filter">{statusFilters.map((status) => { const option = filterList.find((item) => item.id === status); return <button key={status} className={filter === status ? 'selected' : ''} onClick={() => setFilter(status)}><i className={`tile-state state-${status}`} />{option?.label}<span>{option?.count}</span></button> })}</div>
      <div className="wall-layout-controls"><span className="wall-results">{filteredCameras.length} <span>cameras</span></span><select aria-label="Camera grid layout" value={layout} onChange={(event) => setLayout(event.target.value as WallLayout)}>{allLayoutOptions.map((option) => <option key={option.id} value={option.id}>{option.label} · {option.count} tiles</option>)}</select><div className="wall-layout-buttons">{layoutOptions.slice(1, 5).map((option) => <button key={option.id} className={layout === option.id ? 'selected' : ''} title={option.label} aria-label={`${option.label} layout`} onClick={() => setLayout(option.id)}>{option.icon}</button>)}{activeCustomLayout && <button title="Delete custom layout" aria-label={`Delete ${activeCustomLayout.name} layout`} onClick={() => removeCustomLayout(activeCustomLayout.id)}><X /></button>}</div></div>
    </section>
    {saving && <form className="wall-save-view" onSubmit={(event) => { event.preventDefault(); saveCurrentView() }}><label htmlFor="view-name">Save this camera layout</label><input id="view-name" autoFocus placeholder="e.g. Night perimeter" value={viewName} onChange={(event) => setViewName(event.target.value)} maxLength={40} /><button className="wall-button primary" disabled={!viewName.trim()}><Check /> Save view</button><button type="button" className="wall-icon" aria-label="Cancel" onClick={() => setSaving(false)}><X /></button></form>}
    <section className={`wall-stage${layout.startsWith('hero') ? ' stage-hero' : ''}`}>
      <div className={`wall-grid ${activeCustomLayout ? 'layout-custom' : `layout-${layout}`}`} style={activeCustomLayout ? { gridTemplateColumns: `repeat(${activeCustomLayout.columns}, minmax(0, 1fr))`, gridTemplateRows: `repeat(${activeCustomLayout.rows}, minmax(0, 1fr))` } : undefined} aria-label={`${current.label} camera grid`}>
        {pageCameras.length ? pageCameras.map((camera, index) => <CameraTile key={camera.id} camera={camera} groupName={namesFor(camera).join(', ') || 'Unassigned'} index={page * current.count + index} onFocus={openFocus} onReorder={handleReorder} onToast={notify} onContextMenu={openContextMenu} onToggleSelected={toggleSelected} selecting={selecting} selected={selectedCameraIds.has(camera.id)} paused={paused} style={pageStyles[index]} />) : cameras.length ? <div className="wall-empty"><Search /><b>No cameras match</b><span>Try another search or filter.</span><button className="wall-button ghost" onClick={() => { setQuery(''); setFilter('all'); setGroup('all'); setSourceType('all'); setAnalyticsOnly(false) }}>Clear filters</button></div>
          : <div className="wall-empty"><Video /><b>{!camerasLoaded ? 'Loading cameras…' : camerasError ? 'Camera service unavailable' : 'No cameras registered yet'}</b><span>{camerasError ?? (canManage ? 'Add RTSP, USB or file cameras to fill the wall.' : 'An administrator adds cameras in Camera management.')}</span>{camerasLoaded && !camerasError && canManage && <Link className="wall-button primary" href="/cameras">Add camera</Link>}</div>}
        {pageCameras.length > 0 && canManage && Array.from({ length: Math.max(0, current.count - pageCameras.length) }, (_, index) => <button key={`empty-${index}`} style={pageStyles[pageCameras.length + index]} className="wall-add-slot" onClick={() => router.push('/cameras')}><Plus /><span>Add a camera</span></button>)}
      </div>
    </section>
    <footer className="wall-footer"><div className="wall-footer-left"><SystemStatusLabel className="footer-connection" variant="sentence" /><RealtimeIndicator className="footer-connection" /><span className="footer-divider" /><span><b>{activeTiles}</b> / {budget} live tiles</span><span className="footer-divider" /><span><b>{filteredCameras.length}</b> cameras shown</span></div><div className="wall-pagination"><button title="Previous page" aria-label="Previous page" disabled={page === 0} onClick={() => setPage(Math.max(0, page - 1))}><ChevronLeft /></button><span>Page <b>{page + 1}</b> of <b>{pageCount}</b></span><button title="Next page" aria-label="Next page" disabled={page + 1 >= pageCount} onClick={() => setPage(Math.min(page + 1, pageCount - 1))}><ChevronRight /></button><button className="wall-kiosk-button" title="Toggle fullscreen kiosk mode (W)" onClick={enterKiosk}><Expand /></button></div><div className="wall-footer-right"><button onClick={() => setPaused((value) => !value)} title={paused ? 'Resume wall' : 'Pause wall'}>{paused ? <Play /> : <Pause />}{paused ? 'Resume' : 'Pause'}</button><button title="Start live wall guide" onClick={() => setTourStep(0)}><CircleHelp /></button><span className="wall-footer-clock"><WallClock /></span></div></footer>
    {showLayoutBuilder && <CustomLayoutBuilder onClose={() => setShowLayoutBuilder(false)} onSave={(customLayout) => { saveCustomLayout(customLayout); setShowLayoutBuilder(false); notify(`${customLayout.name} layout saved`) }} />}
    {focus && <FocusModal camera={focus} cameras={cameras} onFocus={changeFocus} onClose={clearFocus} onToast={notify} />}
    {contextMenu && <div className="wall-context-backdrop" onClick={() => setContextMenu(null)}><div className="wall-context-menu" role="menu" aria-label={`Actions for ${contextMenu.camera.name}`} style={{ left: contextMenu.x, top: contextMenu.y }} onClick={(event) => event.stopPropagation()}><strong>{contextMenu.camera.name}</strong><button role="menuitem" onClick={() => { openFocus(contextMenu.camera); setContextMenu(null) }}><Maximize2 />Focus camera</button><button role="menuitem" onClick={() => { router.push(`/cameras?camera=${encodeURIComponent(contextMenu.camera.id)}`); setContextMenu(null) }}><CameraIcon />Camera details</button>{canAnalyse && <button role="menuitem" onClick={() => { router.push(`/analytics/new?cameraIds=${encodeURIComponent(contextMenu.camera.id)}`); setContextMenu(null) }}><Sparkles />Configure analytics</button>}<button role="menuitem" onClick={() => { void navigator.clipboard?.writeText(contextMenu.camera.id).then(() => notify('Camera ID copied')); setContextMenu(null) }}><MoreHorizontal />Copy camera ID</button></div></div>}
    {tourStep >= 0 && <div className="wall-tour-backdrop"><section className="wall-tour-card" role="dialog" aria-modal="true" aria-labelledby="wall-tour-title"><div className="wall-tour-step">GUIDE {tourStep + 1} / 4</div><button className="wall-tour-close" aria-label="Close guide" onClick={() => setTourStep(-1)}><X /></button><h2 id="wall-tour-title">{['Browse camera feeds', 'Refine the wall', 'Save operator views', 'Tune stream capacity'][tourStep]}</h2><p>{['Open any tile for focus controls, use the filmstrip to switch cameras, or drag tiles to reorder the current page.', 'Filter by health, group, source, and analytics status, then search across camera names and locations.', 'Save a named view, pin frequently used layouts, or set a default view for the next session.', 'The stream budget limits simultaneous decoders. Pause the wall to reduce live playback while keeping snapshots visible.'][tourStep]}</p><div className="wall-tour-actions"><button onClick={() => setTourStep((step) => Math.max(0, step - 1))} disabled={tourStep === 0}>Back</button><button className="wall-button primary" onClick={() => setTourStep((step) => step === 3 ? -1 : step + 1)}>{tourStep === 3 ? 'Done' : 'Next'}</button></div></section></div>}
    {toast && <div className="wall-toast" role="status"><Check />{toast}</div>}
  </div>
}
