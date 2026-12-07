'use client'

// Live analytics session: what is being watched, how well, and what happened.
// * Displayed cameras: live sub-stream + canvas overlay (DetectionOverlay, shared rAF loop).
// * Every camera (displayed or headless) appears in the health table; "Show"/"Hide" moves it in or out of the
//   display set without restarting analysis (contract §3 display-set).
// * Events rail: initial REST page + WebSocket event_created/event_updated, filtered to this session.
import { useEvidence } from '@/lib/stores/evidence-store'
import { PPE_EVENT_TYPES, ppeEventSummary } from '@/lib/analytics/ppe'
import { eventStamp } from '@/lib/events/stamp'
import { useCan } from '@/lib/services/auth'
import { useCallback, useMemo, useRef, useState } from 'react'
import Link from 'next/link'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Check, Users, Eye, EyeOff, LoaderCircle, Pause, Play, Plus, ShieldAlert, Square, TriangleAlert } from 'lucide-react'
import { CameraPlayer } from '@/components/video/CameraPlayer'
import { DetectionOverlay, type OverlayZone } from '@/components/analytics/DetectionOverlay'
import type { FrameRect } from '@/lib/geometry/frameTransform'
import { useRealtime } from '@/lib/realtime'
import { analyticsService, eventService, eventTitle, type Session, type SessionCamera, type VmsEvent } from '@/lib/services/analytics'
import { useCameraStore } from '@/lib/stores/camera-store'
import './quick-setup.css'
import { mmss, statusText } from '@/lib/analytics/status'
import './session-view.css'

const ALGO_NAMES: Record<string, string> = {
  restricted_zone_intrusion: 'Restricted zone intrusion', object_detection: 'Object detection (preview)', line_counting: 'People / vehicle counting',
}
const MAX_DISPLAYED = 20
const ACTIVE = new Set(['starting', 'running', 'degraded', 'paused'])

function ago(ts: string): string {
  const s = Math.max(0, (Date.now() - new Date(ts).getTime()) / 1000)
  if (s < 60) return `${Math.round(s)} s ago`
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return ''                                   // older: the stamp already shows date and time
}
const withAge = (ts: string) => { const a = ago(ts); return a ? ` · ${a}` : '' }

function zonesOf(config: Record<string, unknown>): OverlayZone[] {
  const zones = (config.zones as OverlayZone[] | undefined) ?? []
  return zones.filter((z) => Array.isArray(z.polygon) && z.polygon.length >= 3)
}

function LiveTile({ session, cam }: { session: Session; cam: SessionCamera }) {
  const camera = useCameraStore((state) => state.cameras.find((c) => c.id === cam.camera_id))
  const rect = useRef<FrameRect | null>(null)
  const onVideoSize = useCallback((r: FrameRect) => { rect.current = r }, [])
  const zones = useMemo(() => zonesOf(cam.config), [cam.config])
  const live = session.status !== 'paused' && session.status !== 'stopped'
  return <figure className="sv-tile">
    <div className="sv-video">
      {camera ? <CameraPlayer camera={camera} quality="tile" mode="live" onVideoSize={onVideoSize}
        overlay={live ? <DetectionOverlay sessionId={session.id} cameraId={cam.camera_id} zones={zones} rect={rect} config={cam.config} /> : null} /> : <div className="sv-missing">Camera removed</div>}
    </div>
    <figcaption>
      <b>{cam.camera_id}</b><span>{camera?.name}</span>
      <em className={`sv-health sv-health-${cam.health}`}>{cam.effective_fps.toFixed(1)} fps · {cam.health}</em>
    </figcaption>
  </figure>
}

function SnapshotThumb({ event, Icon }: { event: VmsEvent; Icon: typeof ShieldAlert }) {
  return event.snapshot_url
    ? <button type="button" className="sv-snap-btn" onClick={() => useEvidence.getState().open(event.id)} title="Open evidence (clip)"><img src={event.snapshot_url} alt={`Snapshot ${event.id}`} loading="lazy" /></button>
    : <div className="sv-noimg"><Icon /></div>
}

/** people_away / proximity / fire-smoke: algorithm-specific detail lines. */
function DetailEventItem({ event, onAck }: { event: VmsEvent; onAck: (id: string) => void }) {
  const p = event.payload as Record<string, unknown>
  const ppeSummary = ppeEventSummary(event)
  let title = ppeSummary?.title ?? eventTitle(event.type)
  const lines: string[] = ppeSummary ? [...ppeSummary.lines] : []
  if (!ppeSummary) {
    if (event.type === 'people_away') {
      const away = (p.away ?? []) as { seat_id: string; away_s: number }[]
      title = `${p.people_away} people away > ${p.away_after_min} min`
      lines.push(away.map((a) => `${a.seat_id} ${mmss(a.away_s)}`).join(' · '))
      lines.push(p.ongoing ? `still away · ${p.occupied ?? '?'} of ${p.seats ?? '?'} working` : `ended · up to ${p.max_people_away ?? p.people_away} away`)
    } else if (event.type.startsWith('proximity_')) {
      title = `${String(p.level ?? '').toUpperCase()}: person near ${p.hazard_class ?? 'vehicle'}`
      lines.push(`distance ${Number(p.distance ?? 0).toFixed(2)} ${p.distance_unit === 'relative' ? '× vehicle width' : ''}${p.walkway ? ' · in walkway' : ''}`)
      if (p.ongoing === false) lines.push(`ended · closest ${Number(p.min_distance ?? 0).toFixed(2)}`)
    } else if (event.type === 'phone_usage') {
      title = `Phone in use${event.track_id !== null ? ` · person #${event.track_id}` : ''}`
      lines.push(`phone seen in ${p.positive_checks ?? '?'} of ${p.checks ?? '?'} checks · confidence ${Number(p.phone_confidence ?? 0).toFixed(2)}`)
      lines.push(p.ongoing === false ? `ended · used for ${mmss(Number(p.duration_s ?? 0))}` : 'still using')
    } else if (['inactivity_detected', 'posture_suspect_sleeping', 'post_unattended'].includes(event.type)) {
      title = event.type === 'post_unattended' ? `${p.zone_name ?? 'Post'} unattended` : event.type === 'posture_suspect_sleeping' ? 'Lying down (possible sleeping)' : 'Motionless person'
      lines.push(`${event.dwell_s !== null ? `for ${mmss(Number(event.dwell_s))}` : ''} · for review — not proof of sleeping`)
      lines.push(p.ongoing === false ? 'ended' : 'ongoing')
    } else if (event.type === 'animal_detected') {
      title = `${String(p.class ?? 'animal')} detected${p.count && Number(p.count) > 1 ? ` (${p.count})` : ''}`
      lines.push(p.ongoing === false ? 'gone' : 'still there')
    } else {
      lines.push(`${event.camera_id}${p.area_growth ? ` · grew ${Math.round(Number(p.area_growth) * 100)} %` : ''}`)
      lines.push(p.ongoing === false ? 'ended' : 'ongoing')
    }
  }
  return <article className={`sv-event sv-sev-${event.severity} ${event.status !== 'new' ? 'is-ack' : ''}`}>
    <SnapshotThumb event={event} Icon={ShieldAlert} />
    <div>
      <b>{title}</b>
      <small>{event.camera_id}</small>
      {lines.map((l) => <small key={l}>{l}</small>)}
      <time dateTime={event.ts}>{eventStamp(event)}{withAge(event.ts)} · {event.severity}</time>
    </div>
    <AckButton event={event} onAck={onAck} />
  </article>
}

const DETAIL_TYPES = new Set(['people_away', 'fire_detected', 'smoke_detected', 'phone_usage', 'inactivity_detected',
  'posture_suspect_sleeping', 'post_unattended', 'animal_detected', ...PPE_EVENT_TYPES])

function EventItem({ event, onAck }: { event: VmsEvent; onAck: (id: string) => void }) {
  const p = event.payload
  if (event.type === 'count_increment') return <CountEventItem event={event} onAck={onAck} />
  if (DETAIL_TYPES.has(event.type) || event.type.startsWith('proximity_'))
    return <DetailEventItem event={event} onAck={onAck} />
  const dwell = p.ongoing === false && p.total_dwell_s !== undefined ? `stayed ${Math.round(p.total_dwell_s)} s` : event.dwell_s !== null ? `${Math.round(event.dwell_s)} s in zone` : ''
  return <article className={`sv-event sv-sev-${event.severity} ${event.status !== 'new' ? 'is-ack' : ''}`}>
    {event.snapshot_url ? <button type="button" className="sv-snap-btn" onClick={() => useEvidence.getState().open(event.id)} title="Open evidence (clip)"><img src={event.snapshot_url} alt={`Snapshot ${event.id}`} loading="lazy" /></button> : <div className="sv-noimg"><ShieldAlert /></div>}
    <div>
      <b>{eventTitle(event.type)}</b>
      <small>{event.camera_id} · {p.zone_name ?? event.zone_id ?? ''}{event.track_id !== null ? ` · #${event.track_id}` : ''}</small>
      <small>{dwell}{p.ongoing ? ' · still inside' : ''}</small>
      <time dateTime={event.ts}>{eventStamp(event)}{withAge(event.ts)} · {event.severity}</time>
    </div>
    <AckButton event={event} onAck={onAck} />
  </article>
}

/** Counting events are batched per line and minute: show the crossings in that window and the running totals. */
function CountEventItem({ event, onAck }: { event: VmsEvent; onAck: (id: string) => void }) {
  const p = event.payload
  const classes = Object.entries(p.by_class ?? {}).map(([cls, v]) => `${v.in + v.out} ${cls}`).join(' · ')
  return <article className={`sv-event sv-sev-info ${event.status !== 'new' ? 'is-ack' : ''}`}>
    {event.snapshot_url ? <button type="button" className="sv-snap-btn" onClick={() => useEvidence.getState().open(event.id)} title="Open evidence (clip)"><img src={event.snapshot_url} alt={`Snapshot ${event.id}`} loading="lazy" /></button> : <div className="sv-noimg"><Users /></div>}
    <div>
      <b>+{p.in ?? 0} in · +{p.out ?? 0} out</b>
      <small>{event.camera_id} · {p.zone_name ?? event.zone_id}{classes ? ` · ${classes}` : ''}</small>
      <small>{p.ongoing ? 'this minute (updating)' : 'one-minute batch'} · total IN {p.totals?.in ?? '–'} / OUT {p.totals?.out ?? '–'}</small>
      <time dateTime={event.ts}>{eventStamp(event)}{withAge(event.ts)}</time>
    </div>
    <AckButton event={event} onAck={onAck} />
  </article>
}

export default function SessionView({ sessionId }: { sessionId: string }) {
  const queryClient = useQueryClient()
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const sessionQuery = useQuery({
    queryKey: ['session', sessionId],
    queryFn: () => analyticsService.get(sessionId),
    refetchInterval: (q) => (q.state.data && !ACTIVE.has(q.state.data.status) ? false : 2000),
    retry: 1,
  })
  const session = sessionQuery.data
  const cameraIds = useMemo(() => session?.cameras.map((c) => c.camera_id) ?? [], [session?.cameras])

  // Events: REST page once, then WebSocket updates merged by id (newest first, bounded).
  const eventsKey = ['session-events', sessionId]
  const eventsQuery = useQuery({
    queryKey: eventsKey,
    queryFn: async () => (await eventService.list({ camera_id: cameraIds, limit: 100 })).filter((e) => e.session_id === sessionId),
    enabled: cameraIds.length > 0,
    staleTime: Infinity,
  })
  const merge = useCallback((event: VmsEvent) => {
    if (event.session_id !== sessionId) return
    queryClient.setQueryData<VmsEvent[]>(eventsKey, (old = []) => [event, ...old.filter((e) => e.id !== event.id)].slice(0, 200))
  }, [queryClient, sessionId]) // eslint-disable-line react-hooks/exhaustive-deps
  useRealtime({ channel: 'events' }, 'event_created', (m) => merge(m.event as unknown as VmsEvent))
  useRealtime({ channel: 'events' }, 'event_updated', (m) => merge(m.event as unknown as VmsEvent))

  const act = async (name: string, fn: () => Promise<Session>) => {
    setBusy(name); setError(null)
    try { queryClient.setQueryData(['session', sessionId], await fn()) } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(null) }
  }
  const toggleDisplay = (cam: SessionCamera) => {
    if (!session) return
    const shown = session.cameras.filter((c) => c.mode === 'displayed').map((c) => c.camera_id)
    const next = cam.mode === 'displayed' ? shown.filter((id) => id !== cam.camera_id) : [...shown, cam.camera_id]
    if (next.length > MAX_DISPLAYED) { setError(`At most ${MAX_DISPLAYED} cameras can be shown live; the rest keep running in the background.`); return }
    void act('display', () => analyticsService.setDisplaySet(sessionId, next))
  }
  const acknowledge = async (id: string) => {
    try { merge(await eventService.update(id, { status: 'acknowledged' })) } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }

  if (sessionQuery.isLoading) return <div className="qs-page"><p className="qs-empty"><LoaderCircle className="qs-spin" /> Loading session…</p></div>
  if (!session) return <div className="qs-page"><p className="qs-empty">Session {sessionId} not found. <Link href="/analytics/new">Start a new analysis</Link></p></div>

  const displayed = session.cameras.filter((c) => c.mode === 'displayed')
  const hasStatus = session.cameras.some((c) => statusText(session.algorithm_id, c.summary as never))
  const learning = session.algorithm_id === 'vacant_seats' && session.cameras.some((c) => {
    const sm = c.summary as Record<string, number> | null
    return !sm || sm.learning > 0 || !sm.seats
  })
  const events = eventsQuery.data ?? []
  const newCount = events.filter((e) => e.status === 'new').length
  const active = ACTIVE.has(session.status)
  return <div className="qs-page">
    <header className="qs-header">
      <Link className="qs-back" href="/analytics/new"><ArrowLeft /> New analysis</Link>
      <div style={{ flex: 1, minWidth: 0 }}>
        <span className="qs-eyebrow">{session.id}</span>
        <h1>{session.name || ALGO_NAMES[session.algorithm_id] || session.algorithm_id}</h1>
        <p>
          <span className={`qs-status qs-status-${session.status}`}><i />{session.status}</span>
          {' · '}{session.totals.cameras} camera{session.totals.cameras === 1 ? '' : 's'} ({session.totals.displayed} live, {session.totals.headless} background)
          {' · '}{session.totals.avg_effective_fps.toFixed(1)} fps avg · {session.totals.events} events
        </p>
      </div>
      <div className="sv-controls">
        {session.status === 'paused'
          ? <button className="qs-secondary" disabled={!!busy} onClick={() => act('resume', () => analyticsService.resume(sessionId))}><Play /> Resume</button>
          : active && <button className="qs-secondary" disabled={!!busy} onClick={() => act('pause', () => analyticsService.pause(sessionId))}><Pause /> Pause</button>}
        {active && <button className="qs-secondary sv-stop" disabled={!!busy} onClick={() => act('stop', () => analyticsService.stop(sessionId))}><Square /> Stop</button>}
        {!active && <Link className="qs-primary" href="/analytics/new"><Plus /> New analysis</Link>}
      </div>
    </header>
    {error && <p className="qs-error sv-banner"><TriangleAlert size={14} /> {error}</p>}
    {learning && <p className="qs-hint sv-banner">Learning seats: a seat appears after someone sits still for {String((session.cameras[0]?.config as Record<string, unknown>)?.seat_learn_s ?? 30)} s and counts after {String((session.cameras[0]?.config as Record<string, unknown>)?.establish_min ?? 2)} min of use. Then leaving it starts the away timer.</p>}
    {session.status === 'degraded' && <p className="qs-warn sv-banner">Some cameras are not delivering frames or the machine is over capacity — see the table below.</p>}

    <div className="sv-layout">
      <section className="sv-main">
        {displayed.length > 0
          ? <div className={`sv-grid sv-grid-${Math.min(displayed.length, 4)}`}>{displayed.map((cam) => <LiveTile key={cam.camera_id} session={session} cam={cam} />)}</div>
          : <p className="qs-empty">All cameras run in the background. Use “Show” below to watch one live.</p>}

        <div className="qs-panel sv-table-panel">
          <h2>Cameras<small>analysis keeps running whether a camera is shown or not</small></h2>
          <table className="sv-table">
            <thead><tr><th>Camera</th><th>Analysis</th><th>Health</th><th>Lag</th><th>{hasStatus ? 'Status' : 'Events'}</th><th /></tr></thead>
            <tbody>{session.cameras.map((cam) => <tr key={cam.camera_id}>
              <td><b>{cam.camera_id}</b></td>
              <td>{cam.effective_fps.toFixed(1)} / {cam.target_fps} fps</td>
              <td><span className={`sv-health sv-health-${cam.health}`}>{cam.health}</span>{cam.last_error && <small className="sv-err" title={cam.last_error}> {cam.last_error}</small>}</td>
              <td>{cam.lag_ms !== null ? `${Math.round(cam.lag_ms)} ms` : '—'}</td>
              <td>{statusText(session.algorithm_id, cam.summary as never) ? <><b className="sv-counts">{statusText(session.algorithm_id, cam.summary as never)}</b><small> · {cam.events_count} events</small></> : cam.events_count}</td>
              <td>{active && <button className="qs-chip" disabled={busy === 'display'} onClick={() => toggleDisplay(cam)}>{cam.mode === 'displayed' ? <><EyeOff /> Hide</> : <><Eye /> Show</>}</button>}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </section>

      <aside className="qs-panel sv-events">
        <h2>Events<small>{newCount} new</small></h2>
        {eventsQuery.isLoading && <p className="qs-empty"><LoaderCircle className="qs-spin" /></p>}
        {!eventsQuery.isLoading && events.length === 0 && <p className="qs-empty">No events yet. They appear here the moment a rule triggers, with a snapshot.</p>}
        <div className="sv-event-list">{events.map((e) => <EventItem key={e.id} event={e} onAck={acknowledge} />)}</div>
      </aside>
    </div>
  </div>
}

/** Acknowledge (operators and administrators); others see the status only. */
function AckButton({ event, onAck }: { event: { id: string; status: string }; onAck: (id: string) => void }) {
  const canAck = useCan('operator')
  return event.status === 'new' && canAck ? <button className="qs-icon" title="Acknowledge" onClick={() => onAck(event.id)}><Check /></button>
    : <span className="sv-acked">{event.status}</span>
}
