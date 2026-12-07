import { afterEach, describe, expect, it, vi } from 'vitest'
import { apiFetch, gateFor, hasRole, refreshSession, type AuthStatus } from './auth'

const me = { username: 'alex', name: 'Alex Morgan', role: 'operator' as const, enabled: true, created_at: 0, last_login_at: null }
const status = (patch: Partial<AuthStatus>): AuthStatus => ({ auth_enabled: true, setup_required: false, setup_allowed_here: true, user: null, ...patch })

describe('roles', () => {
  it('ranks viewer < operator < admin like the backend', () => {
    expect(hasRole(me, 'viewer')).toBe(true)
    expect(hasRole(me, 'operator')).toBe(true)
    expect(hasRole(me, 'admin')).toBe(false)
    expect(hasRole(null, 'viewer')).toBe(false)
  })
})

describe('gateFor', () => {
  it('chooses setup, sign-in or the app', () => {
    expect(gateFor(status({ setup_required: true }))).toEqual({ state: 'setup', me: null })
    expect(gateFor(status({}))).toEqual({ state: 'login', me: null })
    expect(gateFor(status({ user: me }))).toEqual({ state: 'ready', me })
    expect(gateFor(status({ auth_enabled: false }))).toEqual({ state: 'ready', me: null })
  })
})

describe('gateFor with a Demo licence', () => {
  const lic = (state: 'unactivated' | 'active' | 'locked') => ({ enabled: true, edition: 'demo', state, site: null, expires_at: null, seconds_left: 0, reason: null })
  it('asks for a key, runs, or stays locked (locked beats everything)', () => {
    expect(gateFor(status({ license: lic('unactivated') }))).toEqual({ state: 'activate', me: null })
    expect(gateFor(status({ user: me, license: lic('active') }))).toEqual({ state: 'ready', me })
    expect(gateFor(status({ user: me, license: lic('locked') }))).toEqual({ state: 'locked', me: null })
    expect(gateFor(status({ auth_enabled: false, license: lic('locked') }))).toEqual({ state: 'locked', me: null })
  })
  it('ignores the licence in the standard edition', () => {
    expect(gateFor(status({ user: me, license: { ...lic('locked'), enabled: false, state: 'standard' } }))).toEqual({ state: 'ready', me })
  })
})

describe('apiFetch', () => {
  afterEach(() => vi.unstubAllGlobals())
  const res = (status: number) => new Response('{}', { status })

  it('refreshes an expired session once and retries', async () => {
    const calls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      calls.push(url)
      if (url.endsWith('/auth/refresh')) return res(200)
      return calls.filter((u) => u === url).length === 1 ? res(401) : res(200)
    }))
    expect((await apiFetch('/api/v1/cameras')).status).toBe(200)
    expect(calls).toEqual(['/api/v1/cameras', '/api/v1/auth/refresh', '/api/v1/cameras'])
  })

  it('announces sign-in when the refresh fails', async () => {
    const seen: string[] = []
    vi.stubGlobal('window', { dispatchEvent: (e: Event) => seen.push(e.type) })
    vi.stubGlobal('fetch', vi.fn(async () => res(401)))
    expect((await apiFetch('/api/v1/cameras')).status).toBe(401)
    expect(seen).toEqual(['vms:auth-required'])
  })

  it('shares one refresh between concurrent requests', async () => {
    let refreshes = 0
    vi.stubGlobal('fetch', vi.fn(async () => { refreshes += 1; await new Promise((r) => setTimeout(r, 5)); return res(200) }))
    await Promise.all([refreshSession(), refreshSession(), refreshSession()])
    expect(refreshes).toBe(1)
  })
})
