// Event time stamps: the backend stores UTC `ts` plus the site's local date/time/zone (app/events.py). Show those;
// events without them (very old, or a pre-stamp backend) fall back to `ts` in the browser's zone.
export interface StampFields { ts: string; local_date?: string; local_time?: string; tz?: string; tz_abbr?: string; utc_offset?: string }

const p2 = (n: number) => String(n).padStart(2, '0')

// "YYYY-MM-DD HH:MM:SS" of an ISO instant; in the IANA zone `tz` when it is one, else in the browser's zone.
export function isoStamp(iso: string, tz?: string, utcOffset?: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  if (tz) {
    try {
      const f = new Intl.DateTimeFormat('en-CA', { timeZone: tz, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' })
      const v = Object.fromEntries(f.formatToParts(d).map((x) => [x.type, x.value]))
      return `${v.year}-${v.month}-${v.day} ${v.hour}:${v.minute}:${v.second}`
    } catch { /* not an IANA name (e.g. "UTC+05:30") → browser zone */ }
  }
  const m = /^([+-])(\d\d):(\d\d)$/.exec(utcOffset ?? '')
  if (m) {                                    // fixed-offset site zone ("UTC+05:30"): shift by the stored offset
    const u = new Date(d.getTime() + (m[1] === '-' ? -1 : 1) * (Number(m[2]) * 60 + Number(m[3])) * 60000)
    return `${u.getUTCFullYear()}-${p2(u.getUTCMonth() + 1)}-${p2(u.getUTCDate())} ${p2(u.getUTCHours())}:${p2(u.getUTCMinutes())}:${p2(u.getUTCSeconds())}`
  }
  return `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())} ${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`
}

/**
 * The live clock in the site zone. The zone name is whatever the backend reports: an IANA name, or "UTC+05:30" where it
 * cannot name the zone (Windows). The browser throws on the latter, so never hand the name to Intl unguarded.
 */
export function siteClock(now: Date, zone?: string, utcOffset?: string, abbr?: string): { time: string; zone: string } {
  let label = abbr
  if (!label) {
    try {
      label = new Intl.DateTimeFormat('en-US', { timeZone: zone, timeZoneName: 'short' }).formatToParts(now).find((p) => p.type === 'timeZoneName')?.value
    } catch { label = utcOffset ? `UTC${utcOffset}` : '' }
  }
  return { time: isoStamp(now.toISOString(), zone, utcOffset).slice(11), zone: label ?? '' }
}

export const eventDate = (e: StampFields): string => e.local_date ?? isoStamp(e.ts).slice(0, 10)
export const eventTime = (e: StampFields): string => e.local_time ?? isoStamp(e.ts).slice(11)

// "2026-11-16 14:03:22 IST"
export function eventStamp(e: StampFields): string {
  if (e.local_date && e.local_time) return `${e.local_date} ${e.local_time}${e.tz_abbr ? ` ${e.tz_abbr}` : ''}`
  return isoStamp(e.ts)
}
