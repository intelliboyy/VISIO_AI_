import { describe, expect, it } from 'vitest'
import { cleanName, initials } from './profile'

describe('profile helpers', () => {
  it('initials', () => {
    expect(initials('Alex Morgan')).toBe('AM')
    expect(initials('  maria  de la  cruz ')).toBe('MC')
    expect(initials('acme')).toBe('A')
    expect(initials('')).toBe('?')
    expect(initials(null)).toBe('?')
  })
  it('cleanName matches the backend rule (trim, collapse, 1–60)', () => {
    expect(cleanName('  Acme   Steel  Works ')).toEqual({ value: 'Acme Steel Works', valid: true })
    expect(cleanName('   ').valid).toBe(false)
    expect(cleanName('x'.repeat(61)).valid).toBe(false)
  })
})
