import { describe, expect, it } from 'vitest'
import { ppeEventSummary } from './ppe'

describe('ppeEventSummary', () => {
  it('ppe_missing: items, evidence, state', () => {
    const e = { type: 'ppe_missing', track_id: 7, payload: { missing_items: ['helmet', 'vest'], present_items: ['gloves'], unknown_items: ['shoes'], violation_checks: 5, checks: 6, ongoing: true } }
    expect(ppeEventSummary(e)).toEqual({
      title: 'No helmet / safety vest · person #7',
      lines: ['missing in 5 of 6 checks', 'wearing: gloves', 'not visible: safety shoes', 'ongoing'],
    })
    expect(ppeEventSummary({ type: 'ppe_missing', payload: { missing_items: ['helmet'], violation_checks: 3, checks: 3, ongoing: false, duration_s: 75 } })).toEqual({
      title: 'No helmet', lines: ['missing in 3 of 3 checks', 'ended · lasted 1:15'],
    })
  })
  it('phone_in_hand', () => {
    expect(ppeEventSummary({ type: 'phone_in_hand', track_id: 2, payload: { positive_checks: 4, checks: 5, phone_confidence: 0.61, ongoing: true } })).toEqual({
      title: 'Phone in hand · person #2', lines: ['phone seen in 4 of 5 checks · confidence 0.61', 'ongoing'],
    })
  })
  it('talking', () => {
    const s = ppeEventSummary({ type: 'talking', track_id: 1, payload: { with_track_id: 4, distance: 0.34, duration_s: 62, ongoing: false } })!
    expect(s.title).toBe('Standing and talking · person #1')
    expect(s.lines).toEqual(['with person #4 · distance 0.34 person heights', 'standing together for 1:02 · low confidence, for review', 'ended'])
  })
  it('sleeping: still or lying', () => {
    expect(ppeEventSummary({ type: 'sleeping', payload: { posture: 'still', still_s: 300, ongoing: true } })).toEqual({
      title: 'Motionless (possible sleeping)', lines: ['motionless for 5:00 · for review, not proof of sleeping', 'ongoing'],
    })
    expect(ppeEventSummary({ type: 'sleeping', payload: { posture: 'lying', still_s: 15, ongoing: false } })!.title).toBe('Lying down (possible sleeping)')
  })
  it('other event types are not handled; missing payload does not throw', () => {
    expect(ppeEventSummary({ type: 'phone_usage', payload: {} })).toBeNull()
    expect(ppeEventSummary({ type: 'ppe_missing' })!.title).toBe('No protective equipment')
  })
})
