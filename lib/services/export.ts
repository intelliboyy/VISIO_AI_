// History, timeline and export (backend: app/api_events.py, app/event_export.py).
// Dates are calendar days (YYYY-MM-DD) in the SITE time zone; the pure helpers below never read the browser's zone
// unless the site zone is not an IANA name.
import { apiFetch, readApiError } from '@/lib/services/auth'
import { API_BASE } from '@/lib/services/base'
import type { VmsEvent } from '@/lib/services/analytics'

export const SEVERITIES = ['critical', 'high', 'medium', 'low', 'info'] as const
export type Severity = (typeof SEVERITIES)[number]
export type BucketKind = 'hour' | 'day' | 'week'
export type RangePreset = 'today' | 'last7' | 'thisMonth' | 'lastMonth' | 'last6Months'
export interface DateRange { from: string; to: string }
export interface EventFilters { camera_id?: string[]; type?: string[]; severity?: string[]; status?: string[]; department?: string }

// ---------------------------------------------------------------- dates
const p2 = (n: number) => String(n).padStart(2, '0')
const ymd = (y: number, m: number, d: number) => `${y}-${p2(m)}-${p2(d)}`

/** YYYY-MM-DD of `now` in the IANA zone `tz` (browser zone when `tz` is missing or not an IANA name). */
export function localDate(now: Date, tz?: string): string {
  try {
    const f = new Intl.DateTimeFormat('en-CA', { timeZone: tz || undefined, year: 'numeric', month: '2-digit', day: '2-digit' })
    const v = Object.fromEntries(f.formatToParts(now).map((x) => [x.type, x.value]))
    return `${v.year}-${v.month}-${v.day}`
  } catch { return ymd(now.getFullYear(), now.getMonth() + 1, now.getDate()) }
}

const parts = (d: string) => ({ y: Number(d.slice(0, 4)), m: Number(d.slice(5, 7)), d: Number(d.slice(8, 10)) })
const daysIn = (y: number, m: number) => new Date(Date.UTC(y, m, 0)).getUTCDate()
/** Calendar arithmetic on YYYY-MM-DD strings (no time zone involved). */
export function addDays(date: string, n: number): string {
  const { y, m, d } = parts(date)
  const t = new Date(Date.UTC(y, m - 1, d + n))
  return ymd(t.getUTCFullYear(), t.getUTCMonth() + 1, t.getUTCDate())
}
export function addMonths(month: string, n: number): string {
  const idx = Number(month.slice(0, 4)) * 12 + Number(month.slice(5, 7)) - 1 + n
  return `${Math.floor(idx / 12)}-${p2((idx % 12) + 1)}`
}

/** '2026-02' → {from: '2026-02-01', to: '2026-02-28'} */
export function monthRange(month: string): DateRange {
  const { y, m } = { y: Number(month.slice(0, 4)), m: Number(month.slice(5, 7)) }
  return { from: ymd(y, m, 1), to: ymd(y, m, daysIn(y, m)) }
}

/** The current month and the 5 before it, newest first: ['2026-11', '2026-10', …]. */
export function lastMonths(now: Date, tz?: string, count = 6): string[] {
  const cur = localDate(now, tz).slice(0, 7)
  return Array.from({ length: count }, (_, i) => addMonths(cur, -i))
}

export function presetRange(preset: RangePreset, now: Date, tz?: string): DateRange {
  const today = localDate(now, tz)
  const month = today.slice(0, 7)
  switch (preset) {
    case 'today': return { from: today, to: today }
    case 'last7': return { from: addDays(today, -6), to: today }
    case 'thisMonth': return { from: `${month}-01`, to: today }
    case 'lastMonth': return monthRange(addMonths(month, -1))
    case 'last6Months': return { from: `${addMonths(month, -5)}-01`, to: today }
  }
}

/** Inclusive number of days; NaN for an invalid range. */
export function rangeDays(r: DateRange): number {
  const a = Date.parse(`${r.from}T00:00:00Z`), b = Date.parse(`${r.to}T00:00:00Z`)
  return Number.isNaN(a) || Number.isNaN(b) ? NaN : Math.round((b - a) / 86_400_000) + 1
}

// ---------------------------------------------------------------- query / formatting
export type QueryValue = string | number | boolean | null | undefined | readonly (string | number)[]

/** Query string with repeated keys for lists (`type=a&type=b`); empty lists / values and false are left out. */
export function buildQuery(params: Record<string, QueryValue>): string {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '' || v === false) continue
    if (Array.isArray(v)) v.forEach((x) => q.append(k, String(x)))
    else q.append(k, String(v))
  }
  return q.toString()
}

const UNITS = ['B', 'KB', 'MB', 'GB', 'TB']
export function formatBytes(n: number): string {
  if (!Number.isFinite(n) || n < 0) return '—'
  let v = n, i = 0
  while (v >= 1000 && i < UNITS.length - 1) { v /= 1000; i++ }
  return `${i === 0 ? Math.round(v) : v >= 100 ? Math.round(v) : v.toFixed(1)} ${UNITS[i]}`
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
/** Axis label of a bucket from its site-local start ("2026-05-09T14:00:00+02:00"): hour → "14:00", day / week → "9 May". */
export function bucketLabel(kind: BucketKind, startLocal: string): string {
  if (kind === 'hour') return `${startLocal.slice(11, 13)}:${startLocal.slice(14, 16)}`
  const { m, d } = parts(startLocal.slice(0, 10))
  return `${d} ${MONTHS[m - 1] ?? ''}`.trim()
}
/** Full label for tooltips / aria: "Sun 9 May 2026, 14:00" · "Sun 9 May 2026" · "Week of Mon 11 May 2026". */
export function bucketTitle(kind: BucketKind, startLocal: string): string {
  const { y, m, d } = parts(startLocal.slice(0, 10))
  const dow = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][new Date(Date.UTC(y, m - 1, d)).getUTCDay()]
  const day = `${dow} ${d} ${MONTHS[m - 1]} ${y}`
  return kind === 'hour' ? `${day}, ${bucketLabel('hour', startLocal)}` : kind === 'week' ? `Week of ${day}` : day
}

/** The last instant BEFORE an exclusive UTC end ("…T22:00:00.000Z" → "…T21:59:59.999Z"), for the inclusive `to` of /events. */
export function inclusiveEnd(exclusiveEndUtc: string): string {
  const t = Date.parse(exclusiveEndUtc)
  return Number.isNaN(t) ? exclusiveEndUtc : new Date(t - 1).toISOString()
}

// ---------------------------------------------------------------- API
export interface TimelineBucket {
  start_local: string; start_utc: string; count: number
  by_severity: Record<Severity, number>; by_type: Record<string, number>
}
export interface Timeline { tz: string; bucket: BucketKind; from_utc: string; to_utc: string; from: string; to: string; total: number; buckets: TimelineBucket[] }
export interface ExportPreview {
  count: number; images: number; image_bytes: number; clips: number; clip_bytes: number; estimated_bytes: number; from_utc: string; to_utc: string; tz: string
}
export interface EventPage { items: VmsEvent[]; next_cursor: string | null }

export const rangeParams = (r: DateRange) => ({ from: r.from, to: r.to })
const filterParams = (f: EventFilters) => ({ camera_id: f.camera_id, type: f.type, severity: f.severity, status: f.status, department: f.department })

async function getJson<T>(path: string, what: string, signal?: AbortSignal): Promise<T> {
  const r = await apiFetch(`${API_BASE}${path}`, { cache: 'no-store', signal })
  if (!r.ok) throw await readApiError(r, what)
  return r.json()
}

export const exportUrl = (kind: 'export.zip' | 'export.csv', range: DateRange, filters: EventFilters, includeClips = false) =>
  `${API_BASE}/events/${kind}?${buildQuery({ ...rangeParams(range), ...filterParams(filters), include_clips: kind === 'export.zip' && includeClips })}`

export const historyService = {
  timeline: (range: DateRange, filters: EventFilters, bucket: BucketKind | 'auto' = 'auto', signal?: AbortSignal) =>
    getJson<Timeline>(`/events/timeline?${buildQuery({ ...rangeParams(range), ...filterParams(filters), bucket })}`, 'event timeline', signal),
  preview: (range: DateRange, filters: EventFilters, includeClips: boolean, signal?: AbortSignal) =>
    getJson<ExportPreview>(`/events/export/preview?${buildQuery({ ...rangeParams(range), ...filterParams(filters), include_clips: includeClips })}`, 'export preview', signal),
  /** Events between two UTC instants (`to` inclusive), newest first, paged by cursor. */
  events: (sinceUtc: string, untilUtcInclusive: string, filters: EventFilters, cursor?: string | null, limit = 50) =>
    getJson<EventPage>(`/events?${buildQuery({ from: sinceUtc, to: untilUtcInclusive, ...filterParams(filters), cursor, limit })}`, 'events'),
}
