import { create } from 'zustand'
import { createJSONStorage, persist } from 'zustand/middleware'
import { mockCameras, USE_MOCK } from '@/lib/mock/cameras'

export interface CameraGroup {
  id: string
  name: string
  site: string
  description: string
  color: string
}

interface GroupState {
  groups: CameraGroup[]
  assignments: Record<string, string[]>
  createGroup: (input: Omit<CameraGroup, 'id'>) => string
  updateGroup: (id: string, input: Partial<Omit<CameraGroup, 'id'>>) => void
  deleteGroup: (id: string) => void
  assignCamera: (cameraId: string, groupIds: string | string[]) => void
  addCameraGroups: (cameras: Grouped[]) => void
}

export function getCameraGroupIds(value: string | string[] | undefined): string[] {
  return Array.isArray(value) ? value : value ? [value] : []
}

export const GROUP_COLORS = ['cyan', 'green', 'amber', 'violet', 'blue', 'rose', 'orange', 'slate']
export const groupSlug = (name: string) => `group-${name.trim().toLowerCase().replace(/[^a-z0-9]+/g, '-')}`
const demoNames = [...new Set(mockCameras.map((camera) => camera.group))]
const demoGroups: CameraGroup[] = demoNames.map((name, index) => ({
  id: groupSlug(name),
  name,
  site: mockCameras.find((camera) => camera.group === name)?.area ?? 'North Campus',
  description: `${name} camera zone`,
  color: GROUP_COLORS[index % GROUP_COLORS.length],
}))
// Real mode: groups come from the cameras the backend reports (see addCameraGroups); nothing is pre-seeded.
const initialGroups: CameraGroup[] = USE_MOCK ? demoGroups : []
const initialAssignments: Record<string, string[]> = USE_MOCK ? Object.fromEntries(mockCameras.map((camera) => [camera.id, [groupSlug(camera.group)]])) : {}

type Grouped = { id: string; group: string; area?: string }

/**
 * The groups a camera belongs to: what was assigned in this browser, otherwise the camera's own group from the server.
 * An empty assignment is deliberate ("no group") and wins over the server's value.
 */
export function effectiveGroupIds(camera: Grouped, assignments: Record<string, string | string[]>, groups: CameraGroup[]): string[] {
  const assigned = assignments[camera.id]
  if (assigned !== undefined) return getCameraGroupIds(assigned)
  const own = camera.group?.trim().toLowerCase()
  const match = own ? groups.find((group) => group.name.toLowerCase() === own) : undefined
  return match ? [match.id] : []
}

/** Groups to add so that every server-side group of a not-yet-reassigned camera exists. */
export function missingCameraGroups(cameras: Grouped[], assignments: Record<string, string | string[]>, groups: CameraGroup[]): CameraGroup[] {
  const known = new Set(groups.map((group) => group.name.toLowerCase()))
  const added: CameraGroup[] = []
  for (const camera of cameras) {
    const name = camera.group?.trim()
    if (!name || assignments[camera.id] !== undefined || known.has(name.toLowerCase())) continue
    known.add(name.toLowerCase())
    const taken = new Set([...groups, ...added].map((group) => group.id))
    let id = groupSlug(name)
    for (let n = 2; taken.has(id); n += 1) id = `${groupSlug(name)}-${n}`
    added.push({ id, name, site: camera.area ?? '', description: `${name} camera zone`, color: GROUP_COLORS[(groups.length + added.length) % GROUP_COLORS.length] })
  }
  return added
}

/** Versions before 1 seeded the demo groups in real mode too: drop the ones nobody used. */
export function dropUnusedDemoGroups<T extends { groups: CameraGroup[]; assignments: Record<string, string | string[]> }>(state: T): T {
  const used = new Set(Object.values(state.assignments ?? {}).flatMap(getCameraGroupIds))
  return { ...state, groups: (state.groups ?? []).filter((group) => used.has(group.id) || !demoGroups.some((demo) => demo.id === group.id && demo.description === group.description)) }
}

export const useGroupStore = create<GroupState>()(persist((set, get) => ({
  groups: initialGroups,
  assignments: initialAssignments,
  createGroup: (input) => {
    const id = `group-${Date.now().toString(36)}`
    set((state) => ({ groups: [...state.groups, { ...input, id }] }))
    return id
  },
  updateGroup: (id, input) => set((state) => ({ groups: state.groups.map((group) => group.id === id ? { ...group, ...input } : group) })),
  deleteGroup: (id) => set((state) => ({
    groups: state.groups.filter((group) => group.id !== id),
    assignments: Object.fromEntries(Object.entries(state.assignments).map(([cameraId, value]) => [cameraId, getCameraGroupIds(value).filter((groupId) => groupId !== id)])),
  })),
  assignCamera: (cameraId, groupIds) => set((state) => ({ assignments: { ...state.assignments, [cameraId]: Array.isArray(groupIds) ? [...new Set(groupIds)] : groupIds ? [groupIds] : [] } })),
  addCameraGroups: (cameras) => {
    const added = missingCameraGroups(cameras, get().assignments, get().groups)
    if (added.length) set((state) => ({ groups: [...state.groups, ...added] }))
  },
}), {
  name: USE_MOCK ? 'sentinel-vms-groups' : 'sentinel-vms-groups-live',
  storage: createJSONStorage(() => localStorage),
  partialize: ({ groups, assignments }) => ({ groups, assignments }),
  version: 1,
  migrate: (stored) => (USE_MOCK ? stored : dropUnusedDemoGroups(stored as GroupState)) as GroupState,
}))
