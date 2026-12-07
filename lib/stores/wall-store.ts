'use client'

import { create } from 'zustand'
import { createJSONStorage, persist } from 'zustand/middleware'

export type WallLayout = '1x1' | '2x2' | '3x3' | '4x4' | '5x5' | '6x6' | '8x8' | '10x10' | 'hero-1-5' | 'hero-1-7' | 'hero-2-8' | 'hero-1-12' | `custom:${string}`
export interface GridRegion { row: number; column: number; rowSpan: number; columnSpan: number }
export interface CustomLayout { id: string; name: string; rows: number; columns: number; mergedRegions: GridRegion[] }
export interface SavedView { id: string; name: string; layout: WallLayout; filter: string; query: string; cameraIds: string[]; isDefault: boolean; isPinned?: boolean; group?: string; sourceType?: string; analyticsOnly?: boolean }
interface WallState {
  layout: WallLayout
  page: number
  budget: number
  filter: string
  query: string
  group: string
  sourceType: string
  analyticsOnly: boolean
  order: string[]
  savedViews: SavedView[]
  customLayouts: CustomLayout[]
  /** Not persisted: the default saved view is applied once per app start, and never over a view just chosen. */
  viewChosen: boolean
  applyDefaultView: () => void
  setLayout: (layout: WallLayout) => void
  setPage: (page: number) => void
  setBudget: (budget: number) => void
  setFilter: (filter: string) => void
  setQuery: (query: string) => void
  setGroup: (group: string) => void
  setSourceType: (sourceType: string) => void
  setAnalyticsOnly: (analyticsOnly: boolean) => void
  setOrder: (order: string[]) => void
  saveView: (view: SavedView) => void
  renameView: (id: string, name: string) => void
  togglePinnedView: (id: string) => void
  setDefaultView: (id: string) => void
  removeView: (id: string) => void
  saveCustomLayout: (layout: CustomLayout) => void
  removeCustomLayout: (id: string) => void
  loadView: (id: string) => void
}

export const useWallStore = create<WallState>()(persist((set, get) => ({
  viewChosen: false,
  applyDefaultView: () => {
    if (get().viewChosen) return
    const preferred = get().savedViews.find((view) => view.isDefault)
    if (preferred) get().loadView(preferred.id)
    set({ viewChosen: true })
  },
  layout: '4x4', page: 0, budget: 16, filter: 'all', query: '', group: 'all', sourceType: 'all', analyticsOnly: false, order: [], savedViews: [], customLayouts: [],
  setLayout: (layout) => set({ layout, page: 0 }),
  setPage: (page) => set({ page: Math.max(0, page) }),
  setBudget: (budget) => set({ budget: Math.max(1, Math.min(100, Math.round(budget))) }),
  setFilter: (filter) => set({ filter, page: 0 }),
  setQuery: (query) => set({ query, page: 0 }),
  setGroup: (group) => set({ group, page: 0 }),
  setSourceType: (sourceType) => set({ sourceType, page: 0 }),
  setAnalyticsOnly: (analyticsOnly) => set({ analyticsOnly, page: 0 }),
  setOrder: (order) => set({ order }),
  saveView: (view) => set((state) => ({ savedViews: [...state.savedViews.filter((item) => item.id !== view.id), view] })),
  renameView: (id, name) => set((state) => ({ savedViews: state.savedViews.map((view) => view.id === id ? { ...view, name } : view) })),
  togglePinnedView: (id) => set((state) => ({ savedViews: state.savedViews.map((view) => view.id === id ? { ...view, isPinned: !view.isPinned } : view) })),
  setDefaultView: (id) => set((state) => ({ savedViews: state.savedViews.map((view) => ({ ...view, isDefault: view.id === id })) })),
  removeView: (id) => set((state) => ({ savedViews: state.savedViews.filter((view) => view.id !== id) })),
  saveCustomLayout: (layout) => set((state) => ({ customLayouts: [...state.customLayouts.filter((item) => item.id !== layout.id), layout], layout: `custom:${layout.id}`, page: 0 })),
  removeCustomLayout: (id) => set((state) => ({ customLayouts: state.customLayouts.filter((layout) => layout.id !== id), layout: state.layout === `custom:${id}` ? '4x4' : state.layout, page: 0 })),
  loadView: (id) => {
    const view = get().savedViews.find((item) => item.id === id)
    if (view) set({ layout: view.layout, filter: view.filter, query: view.query, group: view.group ?? 'all', sourceType: view.sourceType ?? 'all', analyticsOnly: view.analyticsOnly ?? false, order: view.cameraIds, page: 0, viewChosen: true })
  },
}), { name: 'sentinel-wall-v1', storage: createJSONStorage(() => localStorage), partialize: (state) => ({ layout: state.layout, budget: state.budget, filter: state.filter, query: state.query, group: state.group, sourceType: state.sourceType, analyticsOnly: state.analyticsOnly, order: state.order, savedViews: state.savedViews, customLayouts: state.customLayouts }) as WallState }))
