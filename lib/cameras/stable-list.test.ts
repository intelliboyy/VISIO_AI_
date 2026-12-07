import { describe, expect, it } from 'vitest'
import { mockCameras, type Camera } from '@/lib/mock/cameras'
import { reuseUnchanged } from './stable-list'

const at = (camera: Camera, seconds: number): Camera => ({ ...camera, last_seen: new Date(Date.UTC(2026, 0, 1, 0, 0, seconds)).toISOString() })
const base = mockCameras.slice(0, 3).map((camera) => at(camera, 0))
const copy = () => base.map((camera) => ({ ...camera }))

describe('reuseUnchanged', () => {
  it('returns the previous array when nothing changed', () => {
    expect(reuseUnchanged(base, copy())).toBe(base)
  })
  it('ignores small last_seen movement, keeps large ones', () => {
    expect(reuseUnchanged(base, copy().map((camera) => at(camera, 5)))).toBe(base)
    expect(reuseUnchanged(base, copy().map((camera) => at(camera, 31)))[0]).not.toBe(base[0])
  })
  it('replaces only the camera that changed', () => {
    const next = copy()
    next[1] = { ...next[1], status: 'offline' }
    const merged = reuseUnchanged(base, next)
    expect(merged[0]).toBe(base[0])
    expect(merged[1]).toBe(next[1])
    expect(merged[2]).toBe(base[2])
  })
  it('handles added and removed cameras', () => {
    expect(reuseUnchanged(base, copy().slice(1))).toEqual(base.slice(1))
    expect(reuseUnchanged(base.slice(1), copy())).toHaveLength(3)
  })
})
