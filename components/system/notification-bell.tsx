'use client'

// Topbar bell. Real mode: the newest events as the server routed them to this user (initial /events?limit=10, then the
// WebSocket `events` channel — both already filtered by department on the server). Mock mode: the demo rows.
import { useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { useDismiss } from '@/components/ui/use-dismiss'
import { SEVERITY_ORDER, type Severity } from '@/lib/services/auth'
import { usePreferences } from '@/lib/stores/preferences-store'
import { useQuery } from '@tanstack/react-query'
import { Bell, ChevronRight } from 'lucide-react'
import { useRealtime } from '@/lib/realtime'
import { eventStamp } from '@/lib/events/stamp'
import { eventService, eventTitle } from '@/lib/services/analytics'
import { useMe } from '@/lib/services/auth'
import { addNotification, isAlertSeverity, markAllRead, noDepartmentMessage, seedNotifications, unreadCount, type NotificationItem } from '@/lib/notifications'
import { USE_MOCK } from '@/lib/mock/cameras'

function beep() {
  try {
    const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
    if (!Ctx) return
    const ctx = new Ctx()
    const osc = ctx.createOscillator()
    const gain = ctx.createGain()
    osc.frequency.value = 880
    gain.gain.value = 0.05
    osc.connect(gain).connect(ctx.destination)
    osc.start()
    osc.stop(ctx.currentTime + 0.15)
    osc.onended = () => { void ctx.close() }
  } catch { /* no audio available */ }
}

export function NotificationBell({ muted }: { muted: boolean }) {
  return USE_MOCK ? <MockBell /> : <LiveBell muted={muted} />
}

function MockBell() {
  const [open, setOpen] = useState(false)
  const ref = useDismiss<HTMLDivElement>(open, () => setOpen(false))
  return <div className="popover-anchor" ref={ref}><button className="icon-button notification-button" aria-label="Notifications" onClick={() => setOpen(!open)}><Bell size={17} /><i /></button>
    {open && <div className="popover notifications"><div className="popover-head"><b>Notifications</b><button onClick={() => setOpen(false)}>Mark all read</button></div>
      <div className="notification-row"><span className="severity-dot critical" /><div><b>Restricted zone entry</b><p>CAM-001 · Gate A Entry Lane</p><small>2 min ago</small></div></div>
      <div className="notification-row"><span className="severity-dot high" /><div><b>Vehicle dwell threshold</b><p>CAM-014 · Loading Bay</p><small>18 min ago</small></div></div>
      <Link href="/#events" onClick={() => setOpen(false)}>Open events <ChevronRight size={12} /></Link></div>}</div>
}

function LiveBell({ muted }: { muted: boolean }) {
  const me = useMe()
  const [open, setOpen] = useState(false)
  const [items, setItems] = useState<NotificationItem[]>([])
  const [toast, setToast] = useState<NotificationItem | null>(null)
  const seeded = useRef(false)
  const mutedRef = useRef(muted)
  mutedRef.current = muted
  const minimum = usePreferences((s) => s.preferences.minimumSeverity)
  const shown = (severity: string) => minimum === 'all' || SEVERITY_ORDER.indexOf(severity as Severity) >= SEVERITY_ORDER.indexOf(minimum as Severity)
  const ref = useDismiss<HTMLDivElement>(open, () => setOpen(false))
  const initial = useQuery({ queryKey: ['notifications-initial'], queryFn: () => eventService.list({ limit: 10 }), staleTime: Infinity })
  useEffect(() => {
    if (!initial.data || seeded.current) return
    seeded.current = true
    setItems((current) => { const seed = seedNotifications(initial.data); return current.reduceRight((acc, n) => acc.some((x) => x.id === n.id) ? acc : [n, ...acc], seed) })
  }, [initial.data])
  useRealtime({ channel: 'events' }, 'event_created', (message) => {
    const event = message.event as { id: string; type?: string; severity?: string; camera_id?: string; ts?: string; local_date?: string; local_time?: string }
    setItems((list) => addNotification(list, event))
    if (isAlertSeverity(event.severity ?? '') && shown(event.severity ?? '')) {
      setToast({ id: event.id, type: event.type ?? '', severity: event.severity ?? '', camera_id: event.camera_id ?? '', ts: event.ts ?? '', read: false })
      if (!mutedRef.current) beep()
    }
  })
  useEffect(() => {
    if (!toast) return
    const timer = window.setTimeout(() => setToast(null), 6000)
    return () => window.clearTimeout(timer)
  }, [toast])
  const visible = items.filter((n) => shown(n.severity))
  const unread = unreadCount(visible)
  const empty = noDepartmentMessage(me) ?? 'Alerts appear here once an analytics session is running.'
  return <div className="popover-anchor" ref={ref}>
    <button className="icon-button notification-button" aria-expanded={open} aria-label={unread ? `Notifications, ${unread} unread` : 'Notifications'} onClick={() => setOpen(!open)}><Bell size={17} />{unread > 0 && <i />}</button>
    {toast && !open && <div className="popover notifications" role="status" style={{ top: 44, borderColor: 'var(--red)' }}>
      <div className="notification-row" style={{ borderBottom: 0 }}><span className={`severity-dot ${toast.severity}`} /><div><b>{eventTitle(toast.type)}</b><p>{toast.camera_id} · {toast.severity}</p></div></div></div>}
    {open && <div className="popover notifications"><div className="popover-head"><b>Notifications</b><button onClick={() => setItems((list) => markAllRead(list))}>Mark all read</button></div>
      {visible.length === 0 ? <div className="notification-row"><div><b>No notifications</b><p>{items.length ? 'Lower-priority alerts are hidden (Settings → Alerts & sound).' : empty}</p></div></div>
        : visible.map((n) => <div className="notification-row" key={n.id} style={n.read ? { opacity: 0.7 } : undefined}><span className={`severity-dot ${n.severity}`} />
          <div><b>{eventTitle(n.type)}</b><p>{n.camera_id}</p><small><time dateTime={n.ts}>{eventStamp({ ts: n.ts, local_date: n.local_date, local_time: n.local_time })}</time></small></div></div>)}
      <Link href="/#events" onClick={() => setOpen(false)}>Open events <ChevronRight size={12} /></Link></div>}
  </div>
}
