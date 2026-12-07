import { describe, expect, it } from 'vitest'
import { isLocalHost, normalizeBase } from '../mobile/src/address'

describe('phone app server address', () => {
  it('uses http on the local network', () => {
    expect(normalizeBase('192.168.1.20:8000')).toBe('http://192.168.1.20:8000/api/v1')
    expect(normalizeBase('http://10.0.2.2:8000/api/v1/')).toBe('http://10.0.2.2:8000/api/v1')
    expect(normalizeBase('vms-pc.local:8765')).toBe('http://vms-pc.local:8765/api/v1')
  })
  it('uses https for the tunnel address', () => {
    expect(normalizeBase(' client1.example.com ')).toBe('https://client1.example.com/api/v1')
    expect(normalizeBase('https://client1.example.com/')).toBe('https://client1.example.com/api/v1')
  })
  it('refuses plain http outside the network', () => {
    for (const bad of ['http://client1.example.com', 'http://203.0.113.5:8000', 'HTTP://172.32.0.1']) {
      expect(() => normalizeBase(bad)).toThrow('https')
    }
  })
  it('refuses junk and look-alikes of local addresses', () => {
    for (const bad of ['', 'a b', 'http://user:pw@192.168.1.2', 'ftp://x.example.com', 'https://x.example.com?a=1']) {
      expect(() => normalizeBase(bad)).toThrow()
    }
    for (const host of ['192.168.1.2.example.com', '10.example.com', '8.8.8.8', '[2001:db8::1]']) {
      expect(isLocalHost(host)).toBe(false)
    }
    for (const host of ['localhost', '172.20.1.1', '100.100.1.1', '[::1]', '[fd00::2]']) expect(isLocalHost(host)).toBe(true)
  })
})
