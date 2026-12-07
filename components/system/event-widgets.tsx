'use client'

// Dashboard event widgets backed by the real event engine (/events, /events/stats) and refreshed by the
// WebSocket `events` channel — no polling.
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle } from 'lucide-react'
import { useRealtime } from '@/lib/realtime'
import { eventStamp } from '@/lib/events/stamp'
import { useMe } from '@/lib/services/auth'
import { noDepartmentMessage } from '@/lib/notifications'
import { eventService, eventTitle, type VmsEvent } from '@/lib/services/analytics'

function useEventInvalidation() {
  const queryClient = useQueryClient()
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: ['events-recent'] })
    void queryClient.invalidateQueries({ queryKey: ['events-stats'] })
  }
  useRealtime({ channel: 'events' }, 'event_created', refresh)
  useRealtime({ channel: 'events' }, 'event_updated', refresh)
}

function ago(ts: string): string {
  const s = Math.max(0, (Date.now() - new Date(ts).getTime()) / 1000)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return ''
}


export function EventsTodayValue() {
  useEventInvalidation()
  const { data } = useQuery({ queryKey: ['events-stats'], queryFn: () => eventService.stats('24h'), staleTime: 30_000 })
  const high = (data?.by_severity.high ?? 0) + (data?.by_severity.critical ?? 0)
  return <>
    <div className="kpi-value">{data?.total ?? 0}<span> events</span></div>
    <div className="kpi-foot"><span>{data ? `last 24 h · ${high} high/critical` : 'loading…'}</span></div>
  </>
}

export function RecentEventsList({ onSelect, onOpen }: { onSelect: (cameraId: string) => void; onOpen: (event: VmsEvent) => void }) {
  useEventInvalidation()
  const me = useMe()
  const noDept = noDepartmentMessage(me)
  const { data, isError } = useQuery({ queryKey: ['events-recent'], queryFn: () => eventService.list({ limit: 8 }), staleTime: 30_000 })
  if (!data?.length) return <div className="event-list"><div className="events-empty"><AlertTriangle size={18} /><b>{isError ? 'Event service unavailable' : 'No events yet'}</b><span>{noDept ?? 'Events are produced by analytics sessions. Start one from New analysis.'}</span></div></div>
  return <div className="event-list">{data.map((event) => <button className="event-item" key={event.id} onClick={() => { onSelect(event.camera_id); onOpen(event) }}>
    <span className={`event-severity ${event.severity}`}><AlertTriangle size={14} /></span>
    <span className="event-copy">
      <b>{eventTitle(event.type)}</b>
      <small>{event.camera_id}{event.payload.zone_name ? ` · ${event.payload.zone_name}` : ''}</small>
      <em>{event.payload.class?.toUpperCase() ?? ''}{event.dwell_s !== null ? ` · DWELL ${Math.round(event.dwell_s)} s` : ''}{event.status !== 'new' ? ` · ${event.status.toUpperCase()}` : ''}</em>
    </span>
    <time dateTime={event.ts}>{eventStamp(event)}{ago(event.ts) && <><br />{ago(event.ts)}</>}</time>
  </button>)}</div>
}
