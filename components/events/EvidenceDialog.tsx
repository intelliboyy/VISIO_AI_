'use client'

// Event evidence: the clip (10 s before → 10 s after the alert, from the recording ring buffer) with the tracked box
// replayed over it, or the snapshot while the clip is being prepared / when there is none. Opened from any event's
// snapshot (useEvidence().open(id)). Backend: app/evidence.py, GET /events/{id}/clip (HTTP Range → seeking works).
import { useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, ChevronLeft, ChevronRight, Download, LoaderCircle, Pause, Play, Target, X } from 'lucide-react'
import { boxAt, CLIP_STATUS_TEXT, STEP_S, type TrackPoint } from '@/lib/analytics/evidence'
import { useCan } from '@/lib/services/auth'
import { useDialog } from '@/components/ui/use-dismiss'
import { useEvidence } from '@/lib/stores/evidence-store'
import { eventStamp, isoStamp } from '@/lib/events/stamp'
import { eventService, eventTitle, type VmsEvent } from '@/lib/services/analytics'

const SPEEDS = [0.25, 0.5, 1, 2]
const fmtTime = (iso?: string | null, tz?: string, off?: string) => (iso ? isoStamp(iso, tz, off) : '—')   // date + time in the site zone
const fmtS = (s: number) => `${Math.floor(s / 60)}:${(s % 60).toFixed(1).padStart(4, '0')}`

export default function EvidenceDialog() {
  const { eventId, close } = useEvidence()
  const qc = useQueryClient()
  const canAck = useCan('operator')
  const ev = useQuery({
    queryKey: ['event', eventId], queryFn: () => eventService.get(eventId!), enabled: !!eventId,
    refetchInterval: (q) => (q.state.data?.clip_status === 'pending' ? 2000 : false),       // until the clip is ready
  })
  useDialog(close, !!eventId)
  if (!eventId) return null
  const e = ev.data
  const ack = async () => {
    if (!e) return
    qc.setQueryData(['event', eventId], await eventService.update(e.id, { status: 'acknowledged' }))
    void qc.invalidateQueries({ queryKey: ['events'] })
  }
  return <div className="modal-backdrop evidence-backdrop" role="presentation" onClick={close}>
    <section className="evidence-modal" role="dialog" aria-modal="true" aria-labelledby="evidence-title" onClick={(x) => x.stopPropagation()}>
      <header className="evidence-head">
        <div><span className="eyebrow">{e ? `${e.camera_id} · ${e.id}` : eventId}</span><h2 id="evidence-title">{e ? eventTitle(e.type) : 'Event'}</h2></div>
        <div className="evidence-head-actions">
          {e && <span className={`evidence-sev sev-${e.severity}`}>{e.severity}</span>}
          {e && (e.status === 'new' && canAck
            ? <button type="button" className="button-primary" onClick={() => void ack()}><Check size={14} /> Acknowledge</button>
            : <span className="evidence-status">{e.status.replace('_', ' ')}</span>)}
          <button type="button" className="icon-button" aria-label="Close" onClick={close}><X size={16} /></button>
        </div>
      </header>
      {!e ? <div className="evidence-empty">{ev.error ? 'Event not found' : <LoaderCircle className="spin" />}</div> : <>
        <div className="evidence-media">
          {e.clip_status === 'ready' && e.clip_url ? <ClipPlayer event={e} />
            : <div className="evidence-still">
              {e.snapshot_url ? <img src={e.snapshot_url} alt={`Snapshot ${e.id}`} /> : <div className="evidence-noimg" />}
              <p className={`evidence-clip-note clip-${e.clip_status}`}>{e.clip_status === 'pending' && <LoaderCircle size={13} className="spin" />}
                {CLIP_STATUS_TEXT[e.clip_status] ?? `Clip: ${e.clip_status}`}{e.clip_reason && e.clip_status !== 'pending' ? ` (${e.clip_reason})` : ''}</p>
            </div>}
        </div>
        <dl className="evidence-meta">
          <div><dt>First seen</dt><dd>{fmtTime(e.payload.entered_at, e.tz, e.utc_offset)}</dd></div>
          {e.tz && <div><dt>Time zone</dt><dd>{e.tz} ({e.tz_abbr} {e.utc_offset})</dd></div>}
          <div><dt>Alert</dt><dd><time dateTime={e.ts}>{eventStamp(e)}</time></dd></div>
          <div><dt>Ended</dt><dd>{e.payload.ongoing ? 'ongoing' : fmtTime(e.payload.ended_at, e.tz, e.utc_offset)}</dd></div>
          {e.payload.zone_name && <div><dt>Zone</dt><dd>{e.payload.zone_name}</dd></div>}
          {e.dwell_s != null && <div><dt>Dwell</dt><dd>{e.dwell_s.toFixed(1)} s</dd></div>}
          {e.track_id != null && <div><dt>Track</dt><dd>#{e.track_id}</dd></div>}
          {e.confidence != null && <div><dt>Confidence</dt><dd>{Math.round(e.confidence * 100)} %</dd></div>}
          {e.payload.class && <div><dt>Object</dt><dd>{e.payload.class}</dd></div>}
        </dl>
      </>}
    </section>
  </div>
}

function ClipPlayer({ event }: { event: VmsEvent }) {
  const video = useRef<HTMLVideoElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const [playing, setPlaying] = useState(false)
  const [time, setTime] = useState(0)
  const [duration, setDuration] = useState(event.payload.clip?.duration_s ?? 0)
  const [speed, setSpeed] = useState(1)
  const [showBox, setShowBox] = useState(true)
  const track = useMemo(() => (event.payload.track_path ?? []) as TrackPoint[], [event.payload.track_path])
  const offset = event.payload.clip?.event_offset_s ?? null
  const alertAt = offset == null ? null : Math.max(0, offset)      // < 0: recording began after the alert

  useEffect(() => {                                    // replay the tracked box in sync with the video
    let raf = 0
    const draw = () => {
      const v = video.current
      const c = canvas.current
      if (v && c) {
        const w = c.clientWidth
        const h = c.clientHeight
        if (c.width !== w || c.height !== h) { c.width = w; c.height = h }
        const ctx = c.getContext('2d')!
        ctx.clearRect(0, 0, w, h)
        const box = showBox ? boxAt(track, v.currentTime) : null
        if (box && v.videoWidth) {
          const scale = Math.min(w / v.videoWidth, h / v.videoHeight)          // object-fit: contain
          const dw = v.videoWidth * scale
          const dh = v.videoHeight * scale
          const ox = (w - dw) / 2
          const oy = (h - dh) / 2
          ctx.strokeStyle = '#ff4d5e'
          ctx.lineWidth = 2
          ctx.strokeRect(ox + box[0] * dw, oy + box[1] * dh, (box[2] - box[0]) * dw, (box[3] - box[1]) * dh)
          ctx.fillStyle = '#ff4d5e'
          ctx.font = '600 11px system-ui'
          ctx.fillText(`#${event.track_id ?? ''}`, ox + box[0] * dw + 2, Math.max(12, oy + box[1] * dh - 4))
        }
        setTime((previous) => (Math.abs(v.currentTime - previous) >= 0.1 || v.paused ? v.currentTime : previous))   // ≤ 10 renders/s
      }
      raf = requestAnimationFrame(draw)
    }
    raf = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(raf)
  }, [track, showBox, event.track_id])

  const v = () => video.current!
  const toggle = () => { if (v().paused) void v().play(); else v().pause() }
  const step = (d: number) => { v().pause(); v().currentTime = Math.max(0, Math.min(duration, v().currentTime + d)) }
  return <div className="clip-player">
    <div className="clip-stage">
      <video ref={video} src={event.clip_url!} preload="auto" playsInline muted onClick={toggle} aria-label={`Evidence clip ${event.id}`}
        onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onLoadedMetadata={(x) => setDuration(x.currentTarget.duration || duration)} />
      <canvas ref={canvas} aria-hidden="true" />
    </div>
    {offset != null && offset < 0 && <p className="clip-late">Recording started {(-offset).toFixed(1)} s after the alert (the analysis had just begun), so the clip shows what followed it.</p>}
    <div className="clip-bar">
      <button type="button" className="clip-btn" aria-label={playing ? 'Pause' : 'Play'} onClick={toggle}>{playing ? <Pause size={15} /> : <Play size={15} />}</button>
      <button type="button" className="clip-btn" aria-label="Back one step" title={`Back ${STEP_S} s`} onClick={() => step(-STEP_S)}><ChevronLeft size={15} /></button>
      <button type="button" className="clip-btn" aria-label="Forward one step" title={`Forward ${STEP_S} s`} onClick={() => step(STEP_S)}><ChevronRight size={15} /></button>
      <div className="clip-scrub">
        <input type="range" min={0} max={duration || 0} step={0.05} value={Math.min(time, duration)} aria-label="Position"
          onChange={(x) => { v().currentTime = Number(x.target.value) }} />
        {alertAt != null && duration > 0 && <i className="clip-alert-mark" style={{ left: `${(alertAt / duration) * 100}%` }} title="Alert" />}
      </div>
      <span className="clip-time">{fmtS(time)} / {fmtS(duration)}</span>
      {alertAt != null && <button type="button" className="clip-btn clip-text" onClick={() => { v().currentTime = alertAt; v().pause() }} title="Jump to the alert moment"><Target size={13} /> Alert</button>}
      <select aria-label="Speed" value={speed} onChange={(x) => { const s = Number(x.target.value); setSpeed(s); v().playbackRate = s }}>
        {SPEEDS.map((s) => <option key={s} value={s}>{s}×</option>)}</select>
      {track.length > 0 && <label className="clip-check"><input type="checkbox" checked={showBox} onChange={(x) => setShowBox(x.target.checked)} /> Box</label>}
      <a className="clip-btn clip-text" href={event.clip_url!} download={`${event.id}.mp4`}><Download size={13} /> Download</a>
    </div>
  </div>
}
