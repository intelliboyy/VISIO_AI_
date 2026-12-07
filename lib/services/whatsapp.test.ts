import { describe, expect, it } from 'vitest'
import { formatPhone, normalizeOwnerPhone, windowEndsAt } from '@/lib/services/whatsapp'

describe('normalizeOwnerPhone', () => {
  it.each(['9811122233', '09811122233', '+91 98111 22233', '919811122233', '0091-98111-22233', '(+91) 98111-22233'])('%s → 919811122233', (raw) => {
    expect(normalizeOwnerPhone(raw)).toBe('919811122233')
  })
  it('keeps foreign country codes', () => expect(normalizeOwnerPhone('+44 7911 123456')).toBe('447911123456'))
  it.each(['12345', 'abc', '', '+0 12345678', '1234567'])('rejects %j', (raw) => expect(normalizeOwnerPhone(raw)).toBeNull())
})

describe('formatPhone', () => {
  it('groups Indian numbers', () => expect(formatPhone('919811122233')).toBe('+91 98111 22233'))
  it('leaves others as +digits', () => expect(formatPhone('447911123456')).toBe('+447911123456'))
})

describe('windowEndsAt', () => {
  const now = Date.parse('2026-11-25T12:00:00Z')
  it('is 24 h after the last message while open', () => expect(windowEndsAt('2026-11-25T07:40:21Z', now)?.toISOString()).toBe('2026-11-26T07:40:21.000Z'))
  it('is null once closed or unknown', () => {
    expect(windowEndsAt('2026-11-24T11:00:00Z', now)).toBeNull()
    expect(windowEndsAt(null, now)).toBeNull()
    expect(windowEndsAt('garbage', now)).toBeNull()
  })
})
