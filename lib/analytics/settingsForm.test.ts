import { describe, expect, it } from 'vitest'
import descriptors from './algorithms.fixture.json'
import {
  applyOverride, cameraConfig, fieldPath, fieldsFromSchema, formToSchedule, getPath, scheduleToForm, setCameraValue, setPath, valuesEqual,
} from './settingsForm'

type Desc = { id: string; config_schema: Record<string, unknown>; defaults: Record<string, unknown> }
const byId = (id: string) => (descriptors as unknown as Desc[]).find((d) => d.id === id)!

describe('fieldsFromSchema (real /algorithms descriptors)', () => {
  it('people away: x and y and working hours are the essential fields, in order', () => {
    const fields = fieldsFromSchema(byId('vacant_seats').config_schema as never)
    const essential = fields.filter((f) => f.essential).map((f) => [f.path, f.kind, f.unit])
    expect(essential).toEqual([['away_after_min', 'number', 'min'], ['min_people_away', 'integer', 'people'], ['schedule', 'schedule', undefined]])
    expect(fields.some((f) => f.path === 'max_moving_speed')).toBe(false)                    // internals stay hidden
  })
  it('nested fields get dot paths; enum labels and presets become options', () => {
    const prox = fieldsFromSchema(byId('forklift_proximity').config_schema as never)
    expect(prox.filter((f) => f.essential).map((f) => f.path)).toEqual(['classes.hazard', 'thresholds.warning', 'thresholds.danger'])
    const sev = prox.find((f) => f.path === 'severity_map.danger')!
    expect(sev.kind).toBe('enum')
    expect(sev.options).toContainEqual({ value: 'critical', label: 'Critical' })
    const detect = fieldsFromSchema(byId('restricted_zone_intrusion').config_schema as never).find((f) => f.path === 'target_classes')!
    expect(detect.kind).toBe('presets')
    expect(detect.options?.[0]).toEqual({ value: ['person'], label: 'People' })
  })
  it('every annotated field of every algorithm has a default value', () => {
    for (const d of descriptors as unknown as Desc[]) {
      for (const f of fieldsFromSchema(d.config_schema as never)) expect(getPath(d.defaults, f.path), `${d.id}.${f.path}`).not.toBeUndefined()
    }
  })
})

describe('paths and per-camera overrides', () => {
  const shared = { version: 1, away_after_min: 10, thresholds: { warning: 2, danger: 1 } }
  it('setPath is immutable and creates intermediate objects', () => {
    const next = setPath(shared, 'thresholds.danger', 0.5)
    expect(next.thresholds).toEqual({ warning: 2, danger: 0.5 })
    expect(shared.thresholds.danger).toBe(1)
    expect(setPath({}, 'a.b.c', 1)).toEqual({ a: { b: { c: 1 } } })
  })
  it('a camera stores only what differs; setting it back to the shared value removes the override', () => {
    let o = setCameraValue(shared, undefined, 'away_after_min', 0.5)
    expect(o).toEqual({ away_after_min: 0.5 })
    expect(applyOverride(shared, o).away_after_min).toBe(0.5)
    o = setCameraValue(shared, o, 'away_after_min', 10)
    expect(o).toEqual({})
  })
  it('session-level values (analysis fps) are kept in the override but never written into the config', () => {
    const o = setCameraValue(shared, undefined, '__fps', 2, 5)
    expect(o).toEqual({ __fps: 2 })
    expect(applyOverride(shared, o)).toEqual(shared)
    expect(setCameraValue(shared, o, '__fps', 5, 5)).toEqual({})
  })
  it('cameraConfig merges shared ← override ← geometry (only when enough points)', () => {
    const area = { points: [{ x: 0, y: 0 }, { x: 1, y: 0 }, { x: 1, y: 1 }] }
    const cfg = cameraConfig('vacant_seats', shared, { away_after_min: 1 }, area)
    expect(cfg).toMatchObject({ away_after_min: 1, area: [[0, 0], [1, 0], [1, 1]] })
    expect(cameraConfig('vacant_seats', shared, undefined, { points: [{ x: 0, y: 0 }] })).toEqual(shared)
    const line = cameraConfig('line_counting', {}, undefined, { points: [{ x: 0, y: 0.5 }, { x: 1, y: 0.5 }], inDirection: 'right_to_left' })
    expect(getPath(line, 'lines')).toEqual([{ line_id: 'L1', name: 'Counting line', p1: [0, 0.5], p2: [1, 0.5], in_direction: 'right_to_left' }])
  })
})

describe('working hours widget', () => {
  it('round-trips and defaults to Mon–Fri 09:00–18:00 when switched on', () => {
    expect(scheduleToForm({ always: true, windows: [] })).toEqual({ always: true, weekdaysOnly: true, from: '09:00', to: '18:00' })
    const s = formToSchedule({ always: false, weekdaysOnly: true, from: '08:30', to: '17:00' })
    expect(s).toEqual({ always: false, windows: [{ days: [1, 2, 3, 4, 5], from: '08:30', to: '17:00' }] })
    expect(scheduleToForm(s)).toEqual({ always: false, weekdaysOnly: true, from: '08:30', to: '17:00' })
    expect(formToSchedule({ always: false, weekdaysOnly: false, from: '00:00', to: '23:59' }).windows[0].days).toHaveLength(7)
  })
})

it('helpers', () => {
  expect(fieldPath('config.thresholds.danger')).toBe('thresholds.danger')
  expect(valuesEqual([1, 2], [1, 2])).toBe(true)
})
