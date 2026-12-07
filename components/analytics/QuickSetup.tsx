'use client'

// "New analysis" — pick an algorithm, pick cameras, Start. Nothing else is required:
// * settings come from the chosen algorithm's own schema (essentials first, Advanced collapsed);
// * one set of settings for all selected cameras; any camera can override any of them ("same until changed");
// * drawing is optional per camera (zone / line / area / walkway / exclusion, depending on the algorithm);
// * thumbnails are cached stills (/thumb) — they never refresh and never wake a camera encoder;
// * capacity is predicted by the backend (/analytics/validate) as you choose.
import { sessionHref } from '@/lib/routes'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useRouter, useSearchParams } from 'next/navigation'
import { useDialog } from '@/components/ui/use-dismiss'
import { useReleaseImage } from '@/components/ui/use-release-image'
import { usePreferences } from '@/lib/stores/preferences-store'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, Armchair, ArrowLeftRight, Camera as CameraIcon, Check, Eye, EyeOff, Flame, HardHat, LoaderCircle, Moon, PawPrint, PenLine, Play, RotateCcw, ScanSearch, Search, ShieldAlert, SlidersHorizontal, Smartphone, Square, TriangleAlert, Users, X } from 'lucide-react'
import { CanvasEditorBase } from '@/components/algorithms/shared/CanvasEditorBase'
import { SettingsForm } from '@/components/analytics/SettingsForm'
import { applyOverride, cameraConfig, fieldPath, fieldsFromSchema, GEOMETRY, setCameraValue, setPath, type DrawnGeometry, type GeometrySpec, type Override } from '@/lib/analytics/settingsForm'
import { USE_MOCK, type Camera } from '@/lib/mock/cameras'
import { hasSelfIntersection, type NormalizedPoint } from '@/lib/geometry/polygon'
import { analyticsService, snapshotUrl, thumbUrl, type AlgorithmDescriptor, type CreateSessionInput, type ValidationResult } from '@/lib/services/analytics'
import { useCameraStore } from '@/lib/stores/camera-store'
import { inDescription, type LineDirection } from '@/lib/geometry/countingLine'
import './quick-setup.css'

const ICONS: Record<string, typeof ShieldAlert> = {
  restricted_zone_intrusion: ShieldAlert, object_detection: ScanSearch, line_counting: Users, forklift_proximity: TriangleAlert,
  phone_usage: Smartphone, inactivity: Moon, fire_smoke: Flame, animals: PawPrint, vacant_seats: Armchair,
  ppe_safety: HardHat,
}
const COMING_SOON_REASON: Record<string, string> = {}
const MAX_DISPLAYED = 20
const DEFAULT_DISPLAYED = 4          // live overlays cost browser decode + WebSocket traffic: start small

type Json = Record<string, unknown>
const clone = <T,>(v: T): T => JSON.parse(JSON.stringify(v)) as T

function Thumb({ camera }: { camera: Camera }) {
  const [failed, setFailed] = useState(false)
  const image = useRef<HTMLImageElement>(null)
  useReleaseImage(image, !failed && camera.enabled !== false)
  if (failed || camera.enabled === false) return <span className="qs-thumb qs-thumb-empty"><CameraIcon /></span>
  return <span className="qs-thumb"><img ref={image} src={thumbUrl(camera.id)} alt="" loading="lazy" decoding="async" onError={() => setFailed(true)} /></span>
}

function ZoneDrawer({ camera, spec, initial, onSave, onClose }: { camera: Camera; spec: GeometrySpec; initial: NormalizedPoint[]; onSave: (points: NormalizedPoint[] | undefined) => void; onClose: () => void }) {
  const [points, setPoints] = useState<NormalizedPoint[]>(initial)
  const [background] = useState(() => `${snapshotUrl(camera.id)}?_=${Date.now()}`)   // one frozen frame
  const invalid = points.length >= 3 && hasSelfIntersection(points)
  useDialog(onClose)
  return <div className="qs-modal-backdrop" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
    <section className="qs-modal" role="dialog" aria-modal="true" aria-label={`Draw zone for ${camera.name}`}>
      <header><div><b>{spec.title} · {camera.name}</b><small>{spec.hint}</small></div><button className="qs-icon" aria-label="Close" onClick={onClose}><X /></button></header>
      <CanvasEditorBase camera={camera} points={points} onPointsChange={setPoints} shape="polygon" color="#ef6b5c" backgroundUrl={background} />
      <footer>
        {invalid && <span className="qs-error">Edges cross each other — move a corner.</span>}
        <button className="qs-secondary" onClick={() => onSave(undefined)}>{spec.emptyLabel}</button>
        <button className="qs-secondary" onClick={() => setPoints([])} disabled={!points.length}>Clear</button>
        <button className="qs-primary" disabled={points.length < 3 || invalid} onClick={() => onSave(points)}><Check />Save</button>
      </footer>
    </section>
  </div>
}

function LineDrawer({ camera, initial, onSave, onClose }: { camera: Camera; initial?: DrawnGeometry; onSave: (line: DrawnGeometry | undefined) => void; onClose: () => void }) {
  const [points, setPoints] = useState<NormalizedPoint[]>(initial?.points ?? [])
  const [dir, setDir] = useState<LineDirection>(initial?.inDirection ?? 'left_to_right')
  const [background] = useState(() => `${snapshotUrl(camera.id)}?_=${Date.now()}`)
  const short = points.length === 2 && Math.hypot(points[1].x - points[0].x, points[1].y - points[0].y) < 0.02
  useDialog(onClose)
  return <div className="qs-modal-backdrop" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}>
    <section className="qs-modal" role="dialog" aria-modal="true" aria-label={`Draw counting line for ${camera.name}`}>
      <header><div><b>Counting line · {camera.name}</b><small>Click two points across the path people or vehicles take. Leave it empty to use a line across the middle of the picture.</small></div><button className="qs-icon" aria-label="Close" onClick={onClose}><X /></button></header>
      <CanvasEditorBase camera={camera} points={points} onPointsChange={setPoints} shape="line" color="#ffd23f" backgroundUrl={background} />
      <footer>
        {points.length === 2 && !short && <span className="qs-hint">Counted as <b>IN</b> when {inDescription(points[0], points[1], dir)}; the other way is OUT.</span>}
        {short && <span className="qs-error">The line is too short.</span>}
        <button className="qs-secondary" disabled={points.length !== 2} onClick={() => setDir((d) => d === 'left_to_right' ? 'right_to_left' : 'left_to_right')}><ArrowLeftRight />Flip IN / OUT</button>
        <button className="qs-secondary" onClick={() => onSave(undefined)}>Use middle line</button>
        <button className="qs-primary" disabled={points.length !== 2 || short} onClick={() => onSave({ points, inDirection: dir })}><Check />Save line</button>
      </footer>
    </section>
  </div>
}

function ActiveSessions() {
  const router = useRouter()
  const client = useQueryClient()
  const { data } = useQuery({ queryKey: ['sessions', 'active'], queryFn: () => analyticsService.list(false), refetchInterval: 5000 })
  if (!data?.length) return null
  return <section className="qs-active">
    <h2>Running analyses</h2>
    {data.map((s) => <div key={s.id} className="qs-active-row">
      <span className={`qs-status qs-status-${s.status}`}><i />{s.status}</span>
      <b>{s.name}</b>
      <small>{s.totals.cameras} camera{s.totals.cameras === 1 ? '' : 's'} · {s.totals.avg_effective_fps} fps · {s.totals.events} events</small>
      <button className="qs-secondary" onClick={() => router.push(sessionHref(s.id))}><Activity />Open</button>
      <button className="qs-secondary" onClick={async () => { if (window.confirm(`Stop "${s.name}"?`)) { await analyticsService.stop(s.id); void client.invalidateQueries({ queryKey: ['sessions'] }) } }}><Square />Stop</button>
    </div>)}
  </section>
}

export default function QuickSetup() {
  const router = useRouter()
  const cameras = useCameraStore((state) => state.cameras)
  const { data: algorithmList, error: algorithmsError } = useQuery({ queryKey: ['algorithms'], queryFn: analyticsService.algorithms, staleTime: 60_000 })
  const algorithms = useMemo(() => (algorithmList ?? []).filter((a) => a.id !== 'noop').sort((a, b) => Number(b.available) - Number(a.available)), [algorithmList])
  const preferred = usePreferences((s) => s.preferences.defaultAlgorithm)
  const [chosenAlgorithm, setAlgorithmId] = useState<string | null>(null)
  const algorithmId = chosenAlgorithm ?? (algorithms.find((a) => a.id === preferred)?.available ? preferred : 'restricted_zone_intrusion')
  const algorithm: AlgorithmDescriptor | undefined = algorithms.find((a) => a.id === algorithmId)
  const requested = useSearchParams().get('cameraIds')
  const [selected, setSelected] = useState<string[]>([])
  const [preselected, setPreselected] = useState(false)
  useEffect(() => {                                                    // ?cameraIds= from the live wall: apply once
    if (preselected || !requested || !cameras.length) return
    const wanted = requested.split(',')
    setSelected(cameras.filter((c) => c.enabled !== false && wanted.includes(c.id)).map((c) => c.id))
    setPreselected(true)
  }, [cameras, preselected, requested])
  const [query, setQuery] = useState('')
  const [shared, setShared] = useState<Json>({})                              // settings for all selected cameras
  const [overrides, setOverrides] = useState<Record<string, Override>>({})     // per camera: only what differs
  const [geometry, setGeometry] = useState<Record<string, DrawnGeometry | undefined>>({})
  const [sharedFps, setSharedFps] = useState<number | null>(null)
  const [scope, setScope] = useState<string>('all')                           // 'all' or a camera id
  const [displayed, setDisplayed] = useState<string[] | null>(null)        // null = automatic (first DEFAULT_DISPLAYED)
  const [drawing, setDrawing] = useState<Camera | null>(null)
  const [validation, setValidation] = useState<ValidationResult | null>(null)
  const [starting, setStarting] = useState(false)
  const [startError, setStartError] = useState('')

  const visible = useMemo(() => cameras.filter((c) => !query || `${c.id} ${c.name} ${c.group}`.toLowerCase().includes(query.toLowerCase())), [cameras, query])
  const displaySet = useMemo(() => (displayed ?? selected.slice(0, DEFAULT_DISPLAYED)).filter((id) => selected.includes(id)), [displayed, selected])
  const fps = sharedFps ?? algorithm?.typical_fps ?? 5
  const geometrySpec = GEOMETRY[algorithmId]
  const fields = useMemo(() => fieldsFromSchema(algorithm?.config_schema as never), [algorithm])
  // New algorithm ⇒ its own defaults, no overrides, no drawings (settings of different algorithms never mix).
  useEffect(() => {
    setShared(clone((algorithm?.defaults ?? {}) as Json))
    setOverrides({})
    setGeometry({})
    setSharedFps(null)
    setScope('all')
  }, [algorithm])
  useEffect(() => { if (scope !== 'all' && !selected.includes(scope)) setScope('all') }, [scope, selected])

  const fpsOf = (id: string) => (overrides[id]?.__fps as number | undefined) ?? fps
  const input = useMemo<CreateSessionInput | null>(() => {
    if (!algorithm?.available || !selected.length) return null
    return {
      algorithm_id: algorithmId,
      name: `${algorithm.name} · ${selected.length} camera${selected.length === 1 ? '' : 's'}`,
      cameras: selected.map((id) => ({ camera_id: id, mode: displaySet.includes(id) ? 'displayed' : 'headless',
                                        target_fps: (overrides[id]?.__fps as number | undefined) ?? fps,
                                        config: cameraConfig(algorithmId, shared, overrides[id], geometry[id]) })),
    }
  }, [algorithm, algorithmId, displaySet, fps, geometry, overrides, selected, shared])

  // Settings edits: shared, or one camera's override (stores only what differs from shared).
  const scopeValue = scope === 'all' ? shared : applyOverride(shared, overrides[scope])
  const changeSetting = (path: string, value: unknown) => {
    if (scope === 'all') setShared((cfg) => setPath(cfg, path, value))
    else setOverrides((o) => ({ ...o, [scope]: setCameraValue(shared, o[scope], path, value) }))
  }
  const changeFps = (value: number) => {
    if (scope === 'all') setSharedFps(value)
    else setOverrides((o) => ({ ...o, [scope]: setCameraValue(shared, o[scope], '__fps', value, fps) }))
  }
  const customCount = (id: string) => Object.keys(overrides[id] ?? {}).length

  // Live capacity / conflict check (debounced).
  useEffect(() => {
    if (!input) { setValidation(null); return }
    const timer = window.setTimeout(() => { analyticsService.validate(input).then(setValidation).catch(() => setValidation(null)) }, 350)
    return () => window.clearTimeout(timer)
  }, [input])

  // Field errors from /analytics/validate (paths "config.x.y"): the camera's own, or — for "all" — any inherited one.
  const fieldErrors: Record<string, string> = {}
  for (const e of validation?.errors ?? []) {
    if (!e.path.startsWith('config.') || !e.camera_id) continue
    const path = fieldPath(e.path)
    if (scope === e.camera_id || (scope === 'all' && !(path in (overrides[e.camera_id] ?? {})))) fieldErrors[path] = e.message
  }
  const conflicts = new Map((validation?.errors ?? []).filter((e) => e.camera_id).map((e) => [e.camera_id as string, e.message]))
  const toggle = (id: string) => setSelected((items) => items.includes(id) ? items.filter((x) => x !== id) : [...items, id])
  const toggleDisplayed = (id: string) => setDisplayed(() => {
    const current = displaySet
    if (current.includes(id)) return current.filter((x) => x !== id)
    return current.length >= MAX_DISPLAYED ? current : [...current, id]
  })
  const selectableIds = visible.filter((c) => c.enabled !== false).map((c) => c.id)
  const allVisibleSelected = selectableIds.length > 0 && selectableIds.every((id) => selected.includes(id))

  const start = async () => {
    if (!input) return
    setStarting(true)
    setStartError('')
    try {
      const session = await analyticsService.create(input)
      router.push(sessionHref(session.id))
    } catch (e) {
      setStartError(e instanceof Error ? e.message : 'Could not start the analysis')
      setStarting(false)
    }
  }

  if (USE_MOCK) return <div className="qs-page"><p className="qs-empty">Analytics needs the backend (set NEXT_PUBLIC_USE_MOCK=false).</p></div>

  return <div className="qs-page">
    <header className="qs-header">
      <div><span className="qs-eyebrow">ANALYTICS</span><h1>New analysis</h1><p>Choose what to detect and where. Everything else has sensible defaults — you can start right away.</p></div>
    </header>
    <ActiveSessions />
    {algorithmsError && <p className="qs-error">Cannot reach the analytics service: {(algorithmsError as Error).message}</p>}

    <div className="qs-grid">
      <section className="qs-panel" aria-label="Cameras">
        <h2><span>1</span>Cameras <small>{selected.length} selected</small></h2>
        <div className="qs-cam-tools">
          <label className="qs-search"><Search /><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search cameras" /></label>
          <button className="qs-link" onClick={() => setSelected(allVisibleSelected ? selected.filter((id) => !selectableIds.includes(id)) : [...new Set([...selected, ...selectableIds])])}>{allVisibleSelected ? 'Clear' : 'Select all'}</button>
        </div>
        <div className="qs-cams">{visible.map((c) => {
          const on = selected.includes(c.id)
          const busy = c.analytics.mode !== 'none' && !on
          const conflict = conflicts.get(c.id)
          return <div key={c.id} className={`qs-cam${on ? ' is-on' : ''}${c.enabled === false ? ' is-disabled' : ''}`}>
            <button className="qs-cam-main" onClick={() => c.enabled !== false && toggle(c.id)} disabled={c.enabled === false} aria-pressed={on}>
              <span className="qs-check">{on && <Check />}</span><Thumb camera={c} />
              <span className="qs-cam-text"><b>{c.name}</b><small><i className={`qs-led qs-led-${c.status}`} />{c.id} · {c.status}{busy ? ' · in another analysis' : ''}</small>{conflict && <small className="qs-error">{conflict}</small>}</span>
            </button>
            {on && <div className="qs-cam-actions">
              {geometrySpec && <button className={`qs-chip${geometry[c.id] ? ' is-set' : ''}`} onClick={() => setDrawing(c)} title={geometrySpec.hint}><PenLine />{geometry[c.id] ? geometrySpec.setLabel : geometrySpec.emptyLabel}</button>}
              <button className={`qs-chip${customCount(c.id) ? ' is-set' : ''}`} onClick={() => setScope(c.id)} title="Settings for this camera only"><SlidersHorizontal />{customCount(c.id) ? `Custom (${customCount(c.id)})` : 'Settings'}</button>
              <button className={`qs-chip${displaySet.includes(c.id) ? ' is-set' : ''}`} onClick={() => toggleDisplayed(c.id)} title="Show live overlays for this camera">{displaySet.includes(c.id) ? <Eye /> : <EyeOff />}{displaySet.includes(c.id) ? 'Live view' : 'Background'}</button>
            </div>}
          </div>
        })}{!cameras.length && <p className="qs-empty">No cameras registered yet.</p>}</div>
      </section>

      <section className="qs-panel" aria-label="Detection">
        <h2><span>2</span>What to detect</h2>
        <div className="qs-algos">{algorithms.map((a) => {
          const Icon = ICONS[a.id] ?? ScanSearch
          return <button key={a.id} className={`qs-algo${a.id === algorithmId ? ' is-active' : ''}`} disabled={!a.available} onClick={() => setAlgorithmId(a.id)} aria-pressed={a.id === algorithmId}>
            <Icon /><span><b>{a.name}</b><small>{a.available ? a.description : a.unavailable_reason && a.unavailable_reason !== 'not implemented yet' ? a.unavailable_reason : COMING_SOON_REASON[a.id] ?? 'Coming soon'}</small></span>
            {!a.available && <em>{a.unavailable_reason && a.unavailable_reason !== 'not implemented yet' ? 'Needs model' : 'Coming soon'}</em>}
          </button>
        })}</div>
        {algorithm?.caveats?.[0] && <p className="qs-note">{algorithm.caveats[0]}</p>}
      </section>

      <section className="qs-panel" aria-label="Settings">
        <h2><span>3</span>Settings <small>{algorithm?.name ?? ''}</small></h2>
        {selected.length > 1 || scope !== 'all' ? <div className="qs-scope" role="tablist" aria-label="Settings for">
          <button role="tab" aria-selected={scope === 'all'} className={`qs-chip${scope === 'all' ? ' is-active' : ''}`} onClick={() => setScope('all')}>All cameras</button>
          {selected.map((id) => <button role="tab" key={id} aria-selected={scope === id} className={`qs-chip${scope === id ? ' is-active' : ''}`} onClick={() => setScope(id)}>
            {id}{customCount(id) > 0 && <i>custom</i>}</button>)}
        </div> : null}
        <p className="qs-scope-note">{scope === 'all'
          ? <>Applies to every selected camera{Object.keys(overrides).some((id) => customCount(id)) ? ' (cameras marked custom keep their own changes)' : ''}.</>
          : <>Only <b>{scope}</b>: changes here differ from the shared settings.{customCount(scope) > 0 && <button className="qs-link" onClick={() => setOverrides((o) => { const n = { ...o }; delete n[scope]; return n })}><RotateCcw size={12} /> Reset to shared</button>}</>}</p>
        {fields.length ? <SettingsForm key={`${algorithmId}:${scope}`} fields={fields} value={scopeValue} baseline={scope === 'all' ? undefined : shared}
          onChange={changeSetting} errors={fieldErrors}
          advancedExtra={<label className="qs-field"><span>Analysis rate per camera</span><span className="qs-input"><input type="number" min={0.5} max={15} step={0.5}
            value={scope === 'all' ? fps : fpsOf(scope)} onChange={(e) => changeFps(Math.min(15, Math.max(0.5, Number(e.target.value) || 1)))} /><em>fps</em></span></label>} />
          : <p className="qs-hint">This algorithm has no settings.</p>}
        {geometrySpec && <p className="qs-hint">{geometrySpec.title}: <b>{Object.values(geometry).filter(Boolean).length
          ? `${Object.values(geometry).filter(Boolean).length} camera(s) drawn, others: ${geometrySpec.emptyLabel.toLowerCase()}` : `${geometrySpec.emptyLabel.toLowerCase()} on every camera`}</b> — optional, use the camera's “{geometrySpec.emptyLabel}” chip.</p>}

        <div className="qs-summary">
          {validation ? <>
            <div className="qs-capacity"><span>Expected analysis rate</span><b>{validation.capacity.predicted_effective_fps_per_camera} fps</b><small>per camera · capacity {validation.capacity.available_fps} fps{validation.capacity.measured ? ' (measured)' : ' (estimated)'}</small></div>
            {validation.warnings.map((w) => <p key={w.code + (w.camera_id ?? '')} className="qs-warn">{w.message}</p>)}
            {validation.errors.filter((e) => !e.camera_id).map((e) => <p key={e.code} className="qs-error">{e.message}</p>)}
          </> : <p className="qs-hint">{selected.length ? 'Checking capacity…' : 'Select at least one camera.'}</p>}
          <p className="qs-hint">{displaySet.length} live view{displaySet.length === 1 ? '' : 's'} · {selected.length - displaySet.length} in background (events only — cheaper)</p>
          {startError && <p className="qs-error">{startError}</p>}
          <button className="qs-primary qs-start" disabled={!input || starting || (validation !== null && !validation.valid)} onClick={() => void start()}>{starting ? <LoaderCircle className="qs-spin" /> : <Play />}Start analysis</button>
        </div>
      </section>
    </div>
    {drawing && geometrySpec?.shape === 'line' && <LineDrawer camera={drawing} initial={geometry[drawing.id]} onClose={() => setDrawing(null)}
      onSave={(line) => { setGeometry((g) => ({ ...g, [drawing.id]: line })); setDrawing(null) }} />}
    {drawing && geometrySpec?.shape === 'polygon' && <ZoneDrawer camera={drawing} spec={geometrySpec} initial={geometry[drawing.id]?.points ?? []} onClose={() => setDrawing(null)}
      onSave={(points) => { setGeometry((g) => ({ ...g, [drawing.id]: points ? { points } : undefined })); setDrawing(null) }} />}
  </div>
}
