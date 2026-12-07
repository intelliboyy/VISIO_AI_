import { describe, expect, it } from 'vitest'
import { mmss, statusText } from './status'

describe('statusText', () => {
  it('people away: working / away with longest absence / over limit / learning', () => {
    expect(statusText('vacant_seats', { seats: 0, learning: 0 })).toBe('learning seats…')
    expect(statusText('vacant_seats', { seats: 5, occupied: 4, away: 1, away_over_limit: 0, learning: 1, longest_away_s: 135 }))
      .toBe('4 working · 1 away (longest 2:15) · learning 1')
    expect(statusText('vacant_seats', { seats: 3, occupied: 1, away: 2, away_over_limit: 2, learning: 0, longest_away_s: 700 }))
      .toBe('1 working · 2 away (longest 11:40) · 2 over limit')
  })
  it('other algorithms', () => {
    expect(statusText('line_counting', { in: 3, out: 1 })).toBe('IN 3 · OUT 1')
    expect(statusText('forklift_proximity', { levels: { warning: 1, danger: 0 } })).toBe('1 warning')
    expect(statusText('fire_smoke', { fire: 0, smoke: 0 })).toBe('clear')
    expect(statusText('restricted_zone_intrusion', null)).toBeNull()
    expect(statusText('phone_usage', { phone_in_use: 1 })).toBe('1 using a phone')
    expect(statusText('inactivity', { people: 2, inactive: 1, lying: 0, unattended: 1 })).toBe('2 watched · 1 motionless · post unattended')
  })
  it('ppe_safety', () => {
    expect(statusText('ppe_safety', { people: 0, compliant: 0, violations: 0, by_item: {} })).toBe('no people')
    expect(statusText('ppe_safety', { people: 3, compliant: 3, violations: 0, by_item: {} })).toBe('3 people · all compliant')
    expect(statusText('ppe_safety', { people: 3, compliant: 1, violations: 2, by_item: { helmet: 2, vest: 1 } })).toBe('3 people · 2 missing PPE (helmet 2, vest 1)')
  })
  it('mmss', () => { expect(mmss(0)).toBe('0:00'); expect(mmss(61.9)).toBe('1:01') })
})
