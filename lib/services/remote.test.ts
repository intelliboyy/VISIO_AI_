import { describe, expect, it } from 'vitest'
import { normalizeTunnelUrl } from './remote'

describe('tunnel address', () => {
  it('adds https and trims a trailing slash', () => {
    expect(normalizeTunnelUrl(' client1.example.com/ ')).toBe('https://client1.example.com')
    expect(normalizeTunnelUrl('https://client1.example.com')).toBe('https://client1.example.com')
    expect(normalizeTunnelUrl('')).toBe('')
  })
  it('refuses plain http, paths and bare names', () => {
    for (const bad of ['http://client1.example.com', 'client1.example.com/app', 'localhost', 'https://a b.com']) {
      expect(normalizeTunnelUrl(bad)).toBeNull()
    }
  })
})
