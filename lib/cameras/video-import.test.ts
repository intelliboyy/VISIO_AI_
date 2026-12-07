import { describe, expect, it } from 'vitest'
import { planVideoCameras, videoCameraName } from './video-import'

describe('videoCameraName', () => {
  it('uses the file stem and turns separators into spaces', () => {
    expect(videoCameraName('/media/server/office_sim_new.mp4')).toBe('office sim new')
    expect(videoCameraName('C:\\clips\\North-Entrance.MKV')).toBe('North Entrance')
  })

  it('falls back when a path has no usable stem', () => {
    expect(videoCameraName('/media/.mp4')).toBe('Video camera')
  })
})

describe('planVideoCameras', () => {
  const base = { startId: 'CAM-010', existingIds: ['CAM-001'], loop: true }

  it('creates one camera per file with sequential ids', () => {
    const rows = planVideoCameras(['/media/a.mp4', '/media/b.mp4', '/media/c.mp4'], base)
    expect(rows).toHaveLength(3)
    expect(rows.map((row) => row.id)).toEqual(['CAM-010', 'CAM-011', 'CAM-012'])
    expect(rows.map((row) => row.name)).toEqual(['a', 'b', 'c'])
    expect(rows.map((row) => row.file?.path)).toEqual(['/media/a.mp4', '/media/b.mp4', '/media/c.mp4'])
    expect(rows.every((row) => row.source_type === 'file' && row.file?.loop === true)).toBe(true)
  })

  it('skips ids already in use', () => {
    const rows = planVideoCameras(['/media/a.mp4', '/media/b.mp4'], { ...base, existingIds: ['CAM-011', 'cam-012'] })
    expect(rows.map((row) => row.id)).toEqual(['CAM-010', 'CAM-013'])
  })

  it('deduplicates repeated paths', () => {
    const rows = planVideoCameras(['/media/a.mp4', '/media/a.mp4'], base)
    expect(rows).toHaveLength(1)
    expect(rows[0].id).toBe('CAM-010')
  })

  it('deduplicates colliding names case-insensitively', () => {
    const rows = planVideoCameras(['/one/a.mp4', '/two/A.mp4'], base)
    expect(rows.map((row) => row.name)).toEqual(['a', 'A (2)'])
  })

  it('suffixes a custom id that has no trailing number', () => {
    const rows = planVideoCameras(['/media/a.mp4', '/media/b.mp4'], { ...base, startId: 'STORE' })
    expect(rows.map((row) => row.id)).toEqual(['STORE', 'STORE-2'])
  })

  it('carries shared metadata onto every camera', () => {
    const rows = planVideoCameras(['/media/a.mp4', '/media/b.mp4'], {
      ...base, group: 'Entrance', area: 'North', tags: ['perimeter', 'safety'], loop: false,
    })
    expect(rows.every((row) => row.group === 'Entrance' && row.area === 'North')).toBe(true)
    expect(rows.every((row) => row.tags?.join(',') === 'perimeter,safety')).toBe(true)
    expect(rows.every((row) => row.file?.loop === false)).toBe(true)
  })
})
