'use client'

// App-shell UI state that several parts of the tree open or read (settings, command palette, mobile navigation).
import { create } from 'zustand'

interface UiStore {
  settingsOpen: boolean
  paletteOpen: boolean
  navOpen: boolean          // phone: off-canvas navigation
  collapsed: boolean        // desktop: icon rail
  /** Camera shown in the dashboard's detail drawer. */
  drawerCameraId: string | null
  set: (patch: Partial<Omit<UiStore, 'set'>>) => void
}

export const useUi = create<UiStore>((set) => ({
  settingsOpen: false, paletteOpen: false, navOpen: false, collapsed: false, drawerCameraId: null,
  set: (patch) => set(patch),
}))
