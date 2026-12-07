'use client'

// Canvas overlay for a displayed analytics camera (spec: no per-frame React state).
// ONE shared requestAnimationFrame loop serves every overlay on the page; a canvas is redrawn only when
// a new detection frame (seq) arrived, its size changed, or its stale state flipped (>1.5 s without data
// ⇒ "ANALYSIS STALLED", boxes faded). Coordinates are normalised to the video frame and mapped through the
// player's letterbox rectangle (lib/geometry/frameTransform).
import { useEffect, useRef } from 'react'
import { getContainedFrameRect, normalizedToElement, type FrameRect } from '@/lib/geometry/frameTransform'
import { getRealtime, type DetectionsMessage } from '@/lib/realtime'
import { inNormal, type LineDirection } from '@/lib/geometry/countingLine'

export interface OverlayZone { zone_id: string; name?: string; polygon?: number[][]; whole_frame?: boolean }

interface Entry {
  canvas: HTMLCanvasElement
  cameraId: string
  zones: OverlayZone[]
  config: Record<string, unknown>
  rect: { current: FrameRect | null }
  seq: number
  msgAt: number
  stale: boolean | null
  w: number
  h: number
}

const STALE_MS = 1500
const entries = new Set<Entry>()
let raf = 0
const ZONE_COLOR: Record<string, string> = { idle: '#43c98b', occupied: '#e8b34b', violation: '#f26872', inactive: '#8e9db2' }

function loop(now: number) {
  for (const e of entries) draw(e, now)
  raf = entries.size ? requestAnimationFrame(loop) : 0
}

function draw(e: Entry, now: number) {
  const msg = getRealtime().getLatestDetections(e.cameraId)
  const dpr = window.devicePixelRatio || 1
  const w = e.canvas.clientWidth
  const h = e.canvas.clientHeight
  let dirty = false
  if (w !== e.w || h !== e.h) {
    e.w = w; e.h = h
    e.canvas.width = Math.round(w * dpr); e.canvas.height = Math.round(h * dpr)
    dirty = true
  }
  if (msg && msg.seq !== e.seq) { e.seq = msg.seq; e.msgAt = now; dirty = true }
  const stale = !msg || now - e.msgAt > STALE_MS
  if (stale !== e.stale) { e.stale = stale; dirty = true }
  if (!dirty || !w || !h) return
  const ctx = e.canvas.getContext('2d')
  if (!ctx) return
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.clearRect(0, 0, w, h)
  const frame = msg?.frame_size ? { width: msg.frame_size.w, height: msg.frame_size.h } : { width: 16, height: 9 }
  const rect = e.rect.current && e.rect.current.width > 0 ? e.rect.current : getContainedFrameRect({ x: 0, y: 0, width: w, height: h }, frame)
  const px = (x: number, y: number) => normalizedToElement({ x, y }, rect)
  drawZones(ctx, e.zones, msg, rect, px)
  drawLines(ctx, msg, rect, px)
  drawSeats(ctx, msg, px, e.config, rect)
  drawAlerts(ctx, msg, px)
  drawLinks(ctx, msg, px)
  ctx.globalAlpha = stale ? 0.35 : 1
  for (const o of msg?.objects ?? []) drawObject(ctx, o as DetectionsMessage['objects'][number] & { track_id?: number; state?: Record<string, unknown> }, px)
  ctx.globalAlpha = 1
  if (stale) banner(ctx, rect, msg ? 'ANALYSIS STALLED' : 'Waiting for analysis…', msg ? '#f26872' : '#8e9db2')
}

function drawZones(ctx: CanvasRenderingContext2D, zones: OverlayZone[], msg: DetectionsMessage | undefined, rect: FrameRect, px: (x: number, y: number) => { x: number; y: number }) {
  const states = new Map(((msg?.overlay?.zones ?? []) as { zone_id: string; state: string }[]).map((z) => [z.zone_id, z.state]))
  const live: OverlayZone[] = zones.length ? zones : ((msg?.overlay?.zones ?? []) as { zone_id: string }[]).map((z) => ({ zone_id: z.zone_id, whole_frame: true }))
  for (const z of live) {
    const state = states.get(z.zone_id) ?? 'idle'
    const color = ZONE_COLOR[state] ?? ZONE_COLOR.idle
    ctx.lineWidth = 2
    ctx.strokeStyle = color
    if (z.whole_frame || !z.polygon || z.polygon.length < 3) {
      if (state === 'idle') continue                       // whole-frame zone: only show a border when something happens
      ctx.strokeRect(rect.x + 1, rect.y + 1, rect.width - 2, rect.height - 2)
      continue
    }
    ctx.beginPath()
    z.polygon.forEach(([x, y], i) => { const p = px(x, y); if (i) ctx.lineTo(p.x, p.y); else ctx.moveTo(p.x, p.y) })
    ctx.closePath()
    ctx.fillStyle = `${color}26`
    ctx.fill()
    ctx.stroke()
  }
}

interface OverlayLine { line_id: string; name?: string; p1: number[]; p2: number[]; in_direction: LineDirection; in: number; out: number }

/** Counting lines (contract H: overlay.lines) — geometry comes with the counts, so a default (middle) line is drawn too. */
function drawLines(ctx: CanvasRenderingContext2D, msg: DetectionsMessage | undefined, rect: FrameRect, px: (x: number, y: number) => { x: number; y: number }) {
  for (const ln of (msg?.overlay?.lines ?? []) as OverlayLine[]) {
    if (!ln.p1 || !ln.p2) continue
    const a = px(ln.p1[0], ln.p1[1])
    const b = px(ln.p2[0], ln.p2[1])
    ctx.lineCap = 'round'
    ctx.strokeStyle = 'rgba(0,0,0,.65)'; ctx.lineWidth = 5
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke()
    ctx.strokeStyle = '#ffd23f'; ctx.lineWidth = 3
    ctx.stroke()
    // IN arrow from the midpoint, computed in PIXELS so it is perpendicular on screen
    const n = inNormal({ x: a.x, y: a.y }, { x: b.x, y: b.y }, ln.in_direction)
    const m = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }
    const L = Math.max(14, Math.min(28, rect.height * 0.06))
    const tip = { x: m.x + n.x * L, y: m.y + n.y * L }
    ctx.beginPath(); ctx.moveTo(m.x - n.x * L * 0.4, m.y - n.y * L * 0.4); ctx.lineTo(tip.x, tip.y); ctx.stroke()
    ctx.beginPath()
    ctx.moveTo(tip.x, tip.y)
    ctx.lineTo(tip.x - n.x * 8 - n.y * 6, tip.y - n.y * 8 + n.x * 6)
    ctx.lineTo(tip.x - n.x * 8 + n.y * 6, tip.y - n.y * 8 - n.x * 6)
    ctx.closePath(); ctx.fillStyle = '#ffd23f'; ctx.fill()
    const label = `IN ${ln.in}  ·  OUT ${ln.out}`
    ctx.font = '700 12px ui-monospace, monospace'
    const tw = ctx.measureText(label).width + 12
    // label beside the line on the OUT side, shifted along the line so it never covers the IN arrow
    const tl = Math.hypot(b.x - a.x, b.y - a.y) || 1
    const t = { x: (a.x - b.x) / tl, y: (a.y - b.y) / tl }                    // towards p1
    const half = Math.abs(n.x) * tw / 2 + Math.abs(n.y) * 10 + 6                // box half-extent across the line + gap
    const cx = m.x + t.x * (L + 18) - n.x * half
    const cy = m.y + t.y * (L + 18) - n.y * half
    const lx = Math.min(Math.max(rect.x + 4, cx - tw / 2), rect.x + rect.width - tw - 4)
    const ly = Math.min(Math.max(rect.y + 4, cy - 10), rect.y + rect.height - 24)
    ctx.fillStyle = 'rgba(5,8,11,.8)'; ctx.fillRect(lx, ly, tw, 20)
    ctx.fillStyle = '#ffd23f'; ctx.fillText(label, lx + 6, ly + 14)
  }
}

type Px = (x: number, y: number) => { x: number; y: number }

function label(ctx: CanvasRenderingContext2D, text: string, x: number, y: number, bg: string, fg = '#071116') {
  ctx.font = '600 11px ui-monospace, monospace'
  const tw = ctx.measureText(text).width + 8
  ctx.fillStyle = bg
  ctx.fillRect(x, Math.max(0, y - 15), tw, 15)
  ctx.fillStyle = fg
  ctx.fillText(text, x + 4, Math.max(11, y - 4))
}

const mmss = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`

interface OverlaySeat { seat_id: string; bbox: number[]; state: 'occupied' | 'away'; away_s: number; established: boolean }

/** People away (overlay.seats): learning = grey dashed, occupied = green, away = amber with timer, red once over x. */
function drawSeats(ctx: CanvasRenderingContext2D, msg: DetectionsMessage | undefined, px: Px, config: Record<string, unknown>, rect: FrameRect) {
  const area = msg?.overlay?.area as number[][] | null | undefined
  if (area && area.length >= 3) {
    ctx.setLineDash([6, 4]); ctx.lineWidth = 1.5; ctx.strokeStyle = 'rgba(160,190,220,.8)'
    ctx.beginPath(); area.forEach(([x, y], i) => { const p = px(x, y); if (i) ctx.lineTo(p.x, p.y); else ctx.moveTo(p.x, p.y) }); ctx.closePath(); ctx.stroke()
    ctx.setLineDash([])
  }
  const limit = Number(config.away_after_min ?? 10) * 60
  for (const seat of (msg?.overlay?.seats ?? []) as OverlaySeat[]) {
    const a = px(seat.bbox[0], seat.bbox[1])
    const b = px(seat.bbox[2], seat.bbox[3])
    const over = seat.state === 'away' && seat.away_s >= limit
    const color = !seat.established ? '#8e9db2' : seat.state === 'occupied' ? '#43c98b' : over ? '#f26872' : '#e8b34b'
    ctx.setLineDash(seat.established ? [] : [5, 4])
    ctx.lineWidth = seat.state === 'away' ? 3 : 2
    ctx.strokeStyle = color
    ctx.strokeRect(a.x, a.y, b.x - a.x, b.y - a.y)
    ctx.setLineDash([])
    const text = seat.state === 'away' ? `${seat.seat_id} away ${mmss(seat.away_s)}` : seat.established ? seat.seat_id : `${seat.seat_id} learning`
    label(ctx, text, a.x, b.y + 16 <= rect.y + rect.height ? b.y + 16 : a.y, color)   // below the seat, or above it at the frame edge
  }
}

/** Fire / smoke regions (overlay.alerts). */
function drawAlerts(ctx: CanvasRenderingContext2D, msg: DetectionsMessage | undefined, px: Px) {
  for (const al of (msg?.overlay?.alerts ?? []) as { kind: string; bbox: number[]; conf: number }[]) {
    const a = px(al.bbox[0], al.bbox[1])
    const b = px(al.bbox[2], al.bbox[3])
    const color = al.kind === 'fire' ? '#ff5a3c' : '#b8c4d0'
    ctx.lineWidth = 3; ctx.strokeStyle = color
    ctx.strokeRect(a.x, a.y, b.x - a.x, b.y - a.y)
    label(ctx, `${al.kind.toUpperCase()} ${Math.round(al.conf * 100)}%`, a.x, a.y, color)
  }
}

/** Proximity (overlay.links): segment from the person's feet to the hazard's footprint, coloured by risk. */
function drawLinks(ctx: CanvasRenderingContext2D, msg: DetectionsMessage | undefined, px: Px) {
  const boxes = new Map((msg?.objects ?? []).map((o) => [(o as { track_id?: number }).track_id, o.bbox]))
  for (const ln of (msg?.overlay?.links ?? []) as { a: number; b: number; risk: string; distance: number }[]) {
    const pa = boxes.get(ln.a)
    const pb = boxes.get(ln.b)
    if (!pa || !pb) continue
    const fx = (pa[0] + pa[2]) / 2
    const fy = pa[3]
    const top = pb[3] - 0.25 * (pb[3] - pb[1])                              // footprint strip, same rule as the backend
    const nx = Math.min(Math.max(fx, pb[0]), pb[2])
    const ny = Math.min(Math.max(fy, top), pb[3])
    const p = px(fx, fy)
    const q = px(nx, ny)
    const color = ln.risk === 'danger' ? '#f26872' : '#e8b34b'
    ctx.lineWidth = 3; ctx.strokeStyle = color
    ctx.beginPath(); ctx.moveTo(p.x, p.y); ctx.lineTo(q.x, q.y); ctx.stroke()
    label(ctx, `${ln.risk.toUpperCase()} ${ln.distance.toFixed(2)}`, (p.x + q.x) / 2 + 4, (p.y + q.y) / 2, color)
  }
}

function drawObject(ctx: CanvasRenderingContext2D, o: { bbox?: number[]; class?: string; conf?: number; track_id?: number; state?: Record<string, unknown> }, px: (x: number, y: number) => { x: number; y: number }) {
  if (!o.bbox) return
  const a = px(o.bbox[0], o.bbox[1])
  const b = px(o.bbox[2], o.bbox[3])
  const st = o.state ?? {}
  const color = st.violation || st.risk === 'danger' ? '#f26872' : st.in_zone || st.risk === 'warning' ? '#e8b34b'
    : st.counted || st.seat_id ? '#43c98b' : st.role === 'hazard' ? '#ff9f43' : '#18c7dc'
  ctx.lineWidth = st.violation ? 3 : 2
  ctx.strokeStyle = color
  ctx.strokeRect(a.x, a.y, b.x - a.x, b.y - a.y)
  const dwell = typeof st.dwell_s === 'number' && st.dwell_s > 0 ? ` ${Math.round(st.dwell_s as number)}s` : ''
  const label = `${o.track_id !== undefined ? `#${o.track_id} ` : ''}${o.class ?? ''}${dwell}`
  ctx.font = '600 11px ui-monospace, monospace'
  const tw = ctx.measureText(label).width + 8
  const y = Math.max(0, a.y - 16)
  ctx.fillStyle = color
  ctx.fillRect(a.x, y, tw, 15)
  ctx.fillStyle = '#071116'
  ctx.fillText(label, a.x + 4, y + 11)
  if (st.ppe && typeof st.ppe === 'object') drawPpeChips(ctx, st.ppe as Record<string, string>, a.x, b.y, Math.max(b.x - a.x, 120))
}

const CHIP_COLOR: Record<string, string> = { ok: '#43c98b', missing: '#f26872', unknown: '#8e9db2' }

/** PPE item chips under a person box (state.ppe = {item: ok | missing | unknown}): green ok, red missing, grey dashed unknown. */
function drawPpeChips(ctx: CanvasRenderingContext2D, ppe: Record<string, string>, x0: number, y0: number, maxW: number) {
  ctx.font = '600 10px ui-monospace, monospace'
  let x = x0
  let y = y0 + 3
  for (const [item, status] of Object.entries(ppe)) {
    const color = CHIP_COLOR[status] ?? CHIP_COLOR.unknown
    const w = ctx.measureText(item).width + 10
    if (x > x0 && x + w > x0 + maxW) { x = x0; y += 16 }
    if (status === 'unknown') {
      ctx.setLineDash([3, 2]); ctx.lineWidth = 1; ctx.strokeStyle = color
      ctx.strokeRect(x + 0.5, y + 0.5, w - 1, 13)
      ctx.setLineDash([])
      ctx.fillStyle = 'rgba(5,8,11,.6)'; ctx.fillRect(x + 1, y + 1, w - 2, 12)
      ctx.fillStyle = color
    } else {
      ctx.fillStyle = color; ctx.fillRect(x, y, w, 14)
      ctx.fillStyle = '#071116'
    }
    ctx.fillText(item, x + 5, y + 10.5)
    x += w + 4
  }
}

function banner(ctx: CanvasRenderingContext2D, rect: FrameRect, text: string, color: string) {
  ctx.font = '700 11px ui-monospace, monospace'
  const tw = ctx.measureText(text).width + 14
  ctx.fillStyle = 'rgba(5,8,11,.72)'
  ctx.fillRect(rect.x + 8, rect.y + rect.height - 28, tw, 20)
  ctx.fillStyle = color
  ctx.fillText(text, rect.x + 15, rect.y + rect.height - 14)
}

export function DetectionOverlay({ sessionId, cameraId, zones, rect, config = {} }: { sessionId: string; cameraId: string; zones: OverlayZone[]; rect: { current: FrameRect | null }; config?: Record<string, unknown> }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const zonesRef = useRef(zones)
  zonesRef.current = zones
  const configRef = useRef(config)
  configRef.current = config
  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const rt = getRealtime()
    let unsubscribe = () => {}
    try {
      unsubscribe = rt.subscribe({ channel: 'detections', session_id: sessionId, camera_id: cameraId })
    } catch { /* > 20 detection streams: overlay stays empty (server enforces the same limit) */ }
    rt.connect()
    const entry: Entry = { canvas, cameraId, zones: zonesRef.current, config: configRef.current, rect, seq: -1, msgAt: 0, stale: null, w: 0, h: 0 }
    Object.defineProperty(entry, 'zones', { get: () => zonesRef.current })
    Object.defineProperty(entry, 'config', { get: () => configRef.current })
    entries.add(entry)
    if (!raf) raf = requestAnimationFrame(loop)
    return () => { entries.delete(entry); unsubscribe() }
  }, [sessionId, cameraId, rect])
  return <canvas ref={canvasRef} style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', pointerEvents: 'none' }} aria-hidden="true" />
}
