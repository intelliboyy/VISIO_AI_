// Pure helpers for department notifications: the bell's list, event-type grouping, the "nothing assigned" message.
// The server already filters events by the caller's department; nothing here decides who may see what.
import type { EventTypeInfo, Me } from '@/lib/services/auth'

export interface NotificationItem {
  id: string
  type: string
  severity: string
  camera_id: string
  ts: string
  local_date?: string
  local_time?: string
  read: boolean
}

export const MAX_NOTIFICATIONS = 20
export const NO_DEPARTMENT_MESSAGE = 'No events are assigned to your department. Ask an administrator to add you to one.'

type EventLike = { id: string; type?: string; severity?: string; camera_id?: string; ts?: string; local_date?: string; local_time?: string }

export function toNotification(event: EventLike, read = false): NotificationItem {
  return { id: event.id, type: event.type ?? '', severity: event.severity ?? 'info', camera_id: event.camera_id ?? '', ts: event.ts ?? '',
    local_date: event.local_date, local_time: event.local_time, read }
}

/** Newest first, one row per event id (an existing row keeps its read state), capped. */
export function addNotification(list: NotificationItem[], event: EventLike, max = MAX_NOTIFICATIONS): NotificationItem[] {
  if (list.some((n) => n.id === event.id)) return list
  return [toNotification(event), ...list].slice(0, max)
}

/** Initial list from /events (newest first): everything starts read, so only events that arrive later show the dot. */
export function seedNotifications(events: EventLike[], max = MAX_NOTIFICATIONS): NotificationItem[] {
  return events.slice(0, max).map((e) => toNotification(e, true))
}

export const markAllRead = (list: NotificationItem[]): NotificationItem[] => (list.some((n) => !n.read) ? list.map((n) => ({ ...n, read: true })) : list)
export const unreadCount = (list: NotificationItem[]): number => list.filter((n) => !n.read).length
export const isAlertSeverity = (severity: string): boolean => severity === 'high' || severity === 'critical'

/** Catalogue grouped for the checklist, groups in first-seen order. */
export function groupEventTypes(types: EventTypeInfo[]): { group: string; items: EventTypeInfo[] }[] {
  const groups = new Map<string, EventTypeInfo[]>()
  for (const t of types) groups.set(t.group, [...(groups.get(t.group) ?? []), t])
  return [...groups].map(([group, items]) => ({ group, items }))
}

export const toggleType = (selected: string[], id: string): string[] => (selected.includes(id) ? selected.filter((t) => t !== id) : [...selected, id])

/** The explanation to show instead of an empty event list; null when the user is not affected. */
export function noDepartmentMessage(me: Pick<Me, 'role' | 'department'> | null | undefined): string | null {
  return me && me.role !== 'admin' && !me.department ? NO_DEPARTMENT_MESSAGE : null
}
