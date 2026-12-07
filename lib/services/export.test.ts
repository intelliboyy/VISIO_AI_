import { describe, expect, it } from 'vitest'
import { addDays, bucketLabel, bucketTitle, buildQuery, exportUrl, formatBytes, inclusiveEnd, lastMonths, localDate, monthRange, presetRange, rangeDays } from './export'

// 2026-11-17 00:30 in Tokyo is still 2026-11-16 in UTC and 2026-11-16 in New York
const NOW = new Date('2026-11-16T15:30:00Z')

describe('month and preset ranges', () => {
  it('turns a month into its first and last day, leap years included', () => {
    expect(monthRange('2026-03')).toEqual({ from: '2026-03-01', to: '2026-03-31' })
    expect(monthRange('2026-02')).toEqual({ from: '2026-02-01', to: '2026-02-28' })
    expect(monthRange('2028-02')).toEqual({ from: '2028-02-01', to: '2028-02-29' })
    expect(monthRange('2026-12').to).toBe('2026-12-31')
  })
  it('uses the calendar day of the given zone', () => {
    expect(localDate(NOW, 'Asia/Tokyo')).toBe('2026-11-17')
    expect(localDate(NOW, 'America/New_York')).toBe('2026-11-16')
    expect(localDate(NOW, 'UTC')).toBe('2026-11-16')
  })
  it('computes shortcuts in the site zone', () => {
    expect(presetRange('today', NOW, 'Asia/Tokyo')).toEqual({ from: '2026-11-17', to: '2026-11-17' })
    expect(presetRange('last7', NOW, 'UTC')).toEqual({ from: '2026-11-10', to: '2026-11-16' })
    expect(presetRange('thisMonth', NOW, 'Asia/Tokyo')).toEqual({ from: '2026-11-01', to: '2026-11-17' })
    expect(presetRange('lastMonth', NOW, 'UTC')).toEqual({ from: '2026-10-01', to: '2026-10-31' })
    expect(presetRange('last6Months', NOW, 'UTC')).toEqual({ from: '2026-06-01', to: '2026-11-16' })
  })
  it('crosses year boundaries', () => {
    const jan = new Date('2027-01-10T12:00:00Z')
    expect(presetRange('lastMonth', jan, 'UTC')).toEqual({ from: '2026-12-01', to: '2026-12-31' })
    expect(lastMonths(jan, 'UTC')).toEqual(['2027-01', '2026-12', '2026-11', '2026-10', '2026-09', '2026-08'])
    expect(addDays('2026-12-31', 1)).toBe('2027-01-01')
    expect(addDays('2028-03-01', -1)).toBe('2028-02-29')
  })
  it('counts days inclusively', () => {
    expect(rangeDays({ from: '2026-03-01', to: '2026-03-31' })).toBe(31)
    expect(rangeDays({ from: '2026-03-29', to: '2026-03-29' })).toBe(1)
    expect(rangeDays({ from: 'x', to: '2026-03-29' })).toBeNaN()
  })
})

describe('buildQuery', () => {
  it('repeats multi-value keys and drops empty values', () => {
    expect(buildQuery({ from: '2026-05-01', type: ['ppe', 'phone'], camera_id: [], severity: undefined, include_clips: false, q: '' }))
      .toBe('from=2026-05-01&type=ppe&type=phone')
    expect(buildQuery({ include_clips: true, limit: 50, cursor: null })).toBe('include_clips=true&limit=50')
  })
  it('encodes values', () => {
    expect(buildQuery({ camera_id: ['cam a', 'x&y'] })).toBe('camera_id=cam+a&camera_id=x%26y')
  })
  it('builds the export links with the same parameters', () => {
    const f = { camera_id: ['cam-a'], severity: ['high', 'critical'] }
    expect(exportUrl('export.zip', { from: '2026-05-01', to: '2026-05-31' }, f, true))
      .toBe('/api/v1/events/export.zip?from=2026-05-01&to=2026-05-31&camera_id=cam-a&severity=high&severity=critical&include_clips=true')
    expect(exportUrl('export.csv', { from: '2026-05-01', to: '2026-05-31' }, f, true))
      .toBe('/api/v1/events/export.csv?from=2026-05-01&to=2026-05-31&camera_id=cam-a&severity=high&severity=critical')
  })
})

describe('formatting', () => {
  it('formats bytes in decimal units', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(999)).toBe('999 B')
    expect(formatBytes(1500)).toBe('1.5 KB')
    expect(formatBytes(12_345_678)).toBe('12.3 MB')
    expect(formatBytes(250_000_000)).toBe('250 MB')
    expect(formatBytes(3.2e9)).toBe('3.2 GB')
    expect(formatBytes(-1)).toBe('—')
  })
  it('labels buckets from the site-local start', () => {
    expect(bucketLabel('hour', '2026-03-29T03:00:00+02:00')).toBe('03:00')
    expect(bucketLabel('day', '2026-05-09T00:00:00+02:00')).toBe('9 May')
    expect(bucketLabel('week', '2026-12-28T00:00:00+01:00')).toBe('28 Dec')
    expect(bucketTitle('day', '2026-05-09T00:00:00+02:00')).toBe('Sat 9 May 2026')
    expect(bucketTitle('hour', '2026-03-29T03:00:00+02:00')).toBe('Sun 29 Mar 2026, 03:00')
    expect(bucketTitle('week', '2026-05-11T00:00:00+02:00')).toBe('Week of Mon 11 May 2026')
  })
  it('turns an exclusive UTC end into the inclusive one', () => {
    expect(inclusiveEnd('2026-05-09T22:00:00.000Z')).toBe('2026-05-09T21:59:59.999Z')
    expect(inclusiveEnd('garbage')).toBe('garbage')
  })
})

describe('department filter', () => {
  it('is part of the export link only when chosen', () => {
    const range = { from: '2026-11-01', to: '2026-11-17' }
    expect(exportUrl('export.csv', range, { department: 'plant-head' })).toContain('department=plant-head')
    expect(exportUrl('export.csv', range, {})).not.toContain('department')
  })
})
