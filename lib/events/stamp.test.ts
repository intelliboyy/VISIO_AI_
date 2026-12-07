import { describe, expect, it } from 'vitest'
import { eventDate, eventStamp, eventTime, isoStamp, siteClock } from './stamp'

const stamped = { ts: '2026-11-16T08:33:22.000Z', local_date: '2026-11-16', local_time: '14:03:22', tz: 'Asia/Kolkata', tz_abbr: 'IST', utc_offset: '+05:30' }

describe('eventStamp', () => {
  it('uses the stored site-local fields', () => {
    expect(eventStamp(stamped)).toBe('2026-11-16 14:03:22 IST')
    expect(eventDate(stamped)).toBe('2026-11-16')
    expect(eventTime(stamped)).toBe('14:03:22')
  })
  it('falls back to ts in the browser zone when the fields are missing', () => {
    const d = new Date('2026-11-16T08:33:22.000Z')
    const p = (n: number) => String(n).padStart(2, '0')
    const want = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
    expect(eventStamp({ ts: '2026-11-16T08:33:22.000Z' })).toBe(want)
    expect(eventDate({ ts: '2026-11-16T08:33:22.000Z' })).toBe(want.slice(0, 10))
    expect(eventTime({ ts: '2026-11-16T08:33:22.000Z' })).toBe(want.slice(11))
  })
  it('formats an instant in a given IANA zone and survives a non-IANA name', () => {
    expect(isoStamp('2026-03-29T01:00:00.000Z', 'Europe/Berlin')).toBe('2026-03-29 03:00:00')
    expect(isoStamp('2026-11-16T08:33:22.000Z', 'Asia/Kolkata')).toBe('2026-11-16 14:03:22')
    expect(isoStamp('2026-11-16T08:33:22.000Z', 'UTC+05:30')).toMatch(/^2026-11-16 \d\d:\d\d:\d\d$/)
    expect(isoStamp('2026-11-16T08:33:22.000Z', 'UTC+05:30', '+05:30')).toBe('2026-11-16 14:03:22')
    expect(isoStamp('garbage')).toBe('—')
  })
})

describe('siteClock', () => {
  const now = new Date('2026-11-16T08:33:22.000Z')
  it('shows the site time for an IANA zone', () => {
    expect(siteClock(now, 'Asia/Kolkata', '+05:30', 'IST')).toEqual({ time: '14:03:22', zone: 'IST' })
    expect(siteClock(now, 'UTC')).toEqual({ time: '08:33:22', zone: 'UTC' })
  })
  // What a Windows PC reports. The browser rejects these names: passing one to Intl blanked every screen in 1.2.2.
  it.each([['UTC+05:30', '+05:30', '14:03:22'], ['UTC+00:00', '+00:00', '08:33:22'], ['UTC-08:00', '-08:00', '00:33:22']])('works with the fixed-offset zone %s', (zone, offset, time) => {
    expect(siteClock(now, zone, offset, zone)).toEqual({ time, zone })
    expect(siteClock(now, zone, offset)).toEqual({ time, zone: `UTC${offset}` })
  })
  it('never throws on an unknown zone', () => {
    expect(() => siteClock(now, 'Not/AZone')).not.toThrow()
  })
})
