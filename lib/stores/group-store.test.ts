import { describe, expect, it } from 'vitest'
import { dropUnusedDemoGroups, effectiveGroupIds, groupSlug, missingCameraGroups, type CameraGroup } from './group-store'

const group = (name: string): CameraGroup => ({ id: groupSlug(name), name, site: 'A', description: `${name} camera zone`, color: 'cyan' })
const camera = { id: 'CAM-001', group: 'Loading Bay', area: 'North' }

describe('effectiveGroupIds', () => {
  it("falls back to the camera's server group", () => {
    expect(effectiveGroupIds(camera, {}, [group('Loading Bay')])).toEqual(['group-loading-bay'])
  })
  it('lets a local assignment win, including "no group"', () => {
    expect(effectiveGroupIds(camera, { 'CAM-001': ['group-x'] }, [group('Loading Bay')])).toEqual(['group-x'])
    expect(effectiveGroupIds(camera, { 'CAM-001': [] }, [group('Loading Bay')])).toEqual([])
  })
})

describe('missingCameraGroups', () => {
  it('adds each unknown server group once', () => {
    const added = missingCameraGroups([camera, { ...camera, id: 'CAM-002' }, { id: 'CAM-003', group: '' }], {}, [])
    expect(added.map((g) => g.name)).toEqual(['Loading Bay'])
  })
  it('does not recreate a group the user moved cameras out of', () => {
    expect(missingCameraGroups([camera], { 'CAM-001': [] }, [])).toEqual([])
  })
  it('keeps ids unique when names slugify alike', () => {
    const added = missingCameraGroups([{ id: 'a', group: 'Gate A' }, { id: 'b', group: 'Gate-A' }], {}, [])
    expect(new Set(added.map((g) => g.id)).size).toBe(2)
  })
})

describe('dropUnusedDemoGroups', () => {
  it('removes seeded demo groups unless a camera uses them, and keeps user groups', () => {
    const state = { groups: [group('Gate A'), group('Weighbridge'), group('Mine')], assignments: { 'CAM-001': ['group-weighbridge'] } }
    expect(dropUnusedDemoGroups(state).groups.map((g) => g.name)).toEqual(['Weighbridge', 'Mine'])
  })
})
