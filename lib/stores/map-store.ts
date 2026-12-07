import { create } from 'zustand'
import { createJSONStorage, persist } from 'zustand/middleware'
import { mockCameras, USE_MOCK } from '@/lib/mock/cameras'

export type FloorId = 'G' | '1' | '2'
export interface CameraPosition {
  x: number
  y: number
  floor: FloorId
}

interface MapState {
  positions: Record<string, CameraPosition>
  floorplanDataUrl: string | null
  setPosition: (cameraId: string, position: CameraPosition) => void
  setFloorplan: (dataUrl: string | null) => void
  resetPositions: () => void
}

export function getDefaultCameraPosition(index: number): CameraPosition {
  return {
    x: 12 + (index * 17) % 76,
    y: 13 + (index * 31) % 72,
    floor: (['G', '1', '2'] as const)[index % 3],
  }
}

const mockPositions: Record<string, CameraPosition> = Object.fromEntries(mockCameras.map((camera, index) => [
  camera.id,
  getDefaultCameraPosition(index),
]))
// Real mode: no positions for template cameras; unplaced cameras fall back to getDefaultCameraPosition().
const defaultPositions: Record<string, CameraPosition> = USE_MOCK ? mockPositions : {}

export const useMapStore = create<MapState>()(persist((set) => ({
  positions: defaultPositions,
  floorplanDataUrl: null,
  setPosition: (cameraId, position) => set((state) => ({ positions: { ...state.positions, [cameraId]: position } })),
  setFloorplan: (floorplanDataUrl) => set({ floorplanDataUrl }),
  resetPositions: () => set({ positions: { ...defaultPositions } }),
}), {
  name: USE_MOCK ? 'sentinel-vms-site-map' : 'sentinel-vms-site-map-live',
  storage: createJSONStorage(() => localStorage),
  partialize: ({ positions, floorplanDataUrl }) => ({ positions, floorplanDataUrl }),
}))
