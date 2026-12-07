import { create } from 'zustand'
import { createJSONStorage, persist } from 'zustand/middleware'
import { reuseUnchanged } from '@/lib/cameras/stable-list'
import { mockCameras, USE_MOCK, type Camera } from '@/lib/mock/cameras'
import { cameraService, type CameraInput } from '@/lib/services/cameras'

/**
 * Camera list shared by every page.
 * - Real mode (NEXT_PUBLIC_USE_MOCK=false): starts EMPTY and mirrors the backend registry
 *   (`CameraSync` refreshes it every 5 s). All mutations go through the API first.
 * - Mock mode: the original 100 seeded demo cameras, persisted in localStorage.
 */
interface CameraStore {
  cameras: Camera[]
  loaded: boolean
  error: string | null
  refresh: () => Promise<void>
  create: (input: CameraInput) => Promise<Camera>
  update: (id: string, input: CameraInput) => Promise<Camera>
  remove: (ids: string[]) => Promise<{ removed: string[]; failed: string[] }>
  bulkCreate: (rows: CameraInput[]) => Promise<{ created: Camera[]; failed: { row: number; error: { code: string; message: string } }[] }>
  /** Push update from the WebSocket `camera_status` channel. */
  applyStatus: (id: string, status: Camera['status'], reason: string | null) => void
  // local-only helpers (mock mode / optimistic UI)
  replaceCameras: (cameras: Camera[]) => void
  upsertCamera: (camera: Camera) => void
  removeCameras: (cameraIds: string[]) => void
  resetCameras: () => void
}

const upsert = (cameras: Camera[], camera: Camera, previousId = camera.id) =>
  cameras.some((item) => item.id === previousId)
    ? cameras.map((item) => (item.id === previousId ? camera : item))
    : [...cameras, camera].sort((a, b) => a.id.localeCompare(b.id, undefined, { numeric: true }))

const createStore = (set: (fn: Partial<CameraStore> | ((s: CameraStore) => Partial<CameraStore>)) => void, get: () => CameraStore): CameraStore => ({
  cameras: USE_MOCK ? mockCameras : [],
  loaded: USE_MOCK,
  error: null,
  refresh: async () => {
    if (USE_MOCK) return
    try {
      const fetched = await cameraService.list()
      set((state) => ({ cameras: reuseUnchanged(state.cameras, fetched), loaded: true, error: null }))
    } catch (error) {
      set({ loaded: true, error: error instanceof Error ? error.message : 'Camera service unavailable' })
    }
  },
  create: async (input) => {
    const camera = await cameraService.create(input)
    set((state) => ({ cameras: upsert(state.cameras, camera) }))
    return camera
  },
  update: async (id, input) => {
    const camera = await cameraService.update(id, input)
    set((state) => ({ cameras: upsert(state.cameras, camera, id) }))
    return camera
  },
  remove: async (ids) => {
    const results = await Promise.allSettled(ids.map((id) => cameraService.remove(id)))
    const removed = ids.filter((_, i) => results[i].status === 'fulfilled')
    set((state) => ({ cameras: state.cameras.filter((camera) => !removed.includes(camera.id)) }))
    return { removed, failed: ids.filter((id) => !removed.includes(id)) }
  },
  bulkCreate: async (rows) => {
    const result = await cameraService.bulkCreate(rows)
    await get().refresh()
    return result
  },
  applyStatus: (id, status, reason) => set((state) => {
    const current = state.cameras.find((camera) => camera.id === id)
    if (!current || (current.status === status && (current.status_reason ?? null) === reason)) return {}
    return { cameras: state.cameras.map((camera) => camera === current ? { ...camera, status, status_reason: reason } : camera) }
  }),
  replaceCameras: (cameras) => set({ cameras }),
  upsertCamera: (camera) => set((state) => ({ cameras: upsert(state.cameras, camera) })),
  removeCameras: (cameraIds) => set((state) => ({ cameras: state.cameras.filter((camera) => !cameraIds.includes(camera.id)) })),
  resetCameras: () => set({ cameras: USE_MOCK ? mockCameras : [] }),
})

export const useCameraStore = USE_MOCK
  ? create<CameraStore>()(persist((set, get) => createStore(set, get), {
    name: 'sentinel-vms-cameras',
    storage: createJSONStorage(() => localStorage),
    partialize: ({ cameras }) => ({ cameras }) as Partial<CameraStore>,
  }))
  : create<CameraStore>()((set, get) => createStore(set, get))
