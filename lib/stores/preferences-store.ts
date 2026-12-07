'use client'

// Per-browser display and alert preferences. One store for the whole app (previously held by the dashboard, so they
// were lost on every other page). Storage keys are unchanged: 'sentinel-preferences' (JSON) and 'sentinel-theme'.
import { create } from 'zustand'

export interface Preferences {
  theme: string
  accent: string
  density: string
  reduceMotion: boolean
  muteAlarms: boolean
  desktopNotifications: boolean
  minimumSeverity: string
  defaultAlgorithm: string
  timezone: string
  emailNotifications: boolean
  retentionDays: number
  cameraBudget: number
  snapshotRefresh: string
}

/** Bumped when a stored value must be reset (v2: three settings that had no effect before now do something). */
const VERSION = 2
export const PREFERENCES_KEY = 'sentinel-preferences'
export const THEME_KEY = 'sentinel-theme'

export const defaults: Preferences = {
  theme: 'dark', accent: 'cyan', density: 'comfortable', reduceMotion: false,
  muteAlarms: false, desktopNotifications: true, minimumSeverity: 'all',
  defaultAlgorithm: 'restricted_zone_intrusion', timezone: 'America/Los_Angeles',
  emailNotifications: true, retentionDays: 30, cameraBudget: 16, snapshotRefresh: '3 seconds',
}
export const ACCENTS = [{ id: 'cyan', color: '#18c7dc' }, { id: 'blue', color: '#4b8ef2' }, { id: 'indigo', color: '#8b7cf6' }, { id: 'emerald', color: '#35b87c' }, { id: 'amber', color: '#e8a93c' }, { id: 'rose', color: '#ee6b83' }]
export const TIMEZONES = ['America/Los_Angeles', 'America/Denver', 'America/Chicago', 'America/New_York', 'Europe/London', 'UTC']
export const SNAPSHOT_REFRESH: Record<string, number> = { '1 second': 1000, '3 seconds': 3000, '5 seconds': 5000, '10 seconds': 10000 }

export function parsePreferences(value: string): Preferences {
  const parsed = JSON.parse(value) as Partial<Preferences> & { version?: number }
  const { version, ...stored } = parsed
  const next: Preferences = { ...defaults, ...stored }
  if ((version ?? 1) < VERSION) {
    next.minimumSeverity = defaults.minimumSeverity
    next.defaultAlgorithm = defaults.defaultAlgorithm
    next.snapshotRefresh = defaults.snapshotRefresh
  }
  if (!['dark', 'light', 'system'].includes(next.theme) || !ACCENTS.some((item) => item.id === next.accent) || !['comfortable', 'compact'].includes(next.density) || !TIMEZONES.includes(next.timezone) || !Number.isInteger(next.cameraBudget) || next.cameraBudget < 1 || next.cameraBudget > 25 || !Number.isInteger(next.retentionDays) || next.retentionDays < 7 || next.retentionDays > 365) throw new Error('Invalid preferences')
  return next
}

export const serializePreferences = (preferences: Preferences) => JSON.stringify({ version: VERSION, ...preferences })

export const isDarkTheme = (theme: string) => theme === 'dark' || (theme === 'system' && window.matchMedia('(prefers-color-scheme: dark)').matches)

/** Reflect the preferences on <html>. The same rules run before first paint (see app/layout.tsx). */
export function applyPreferences(preferences: Preferences): void {
  const root = document.documentElement
  const dark = isDarkTheme(preferences.theme)
  root.classList.toggle('dark', dark)
  root.classList.toggle('light', !dark)
  root.style.colorScheme = dark ? 'dark' : 'light'
  root.dataset.accent = preferences.accent
  root.classList.toggle('reduce-motion', preferences.reduceMotion)
  root.classList.toggle('compact-density', preferences.density === 'compact')
}

function read(): Preferences {
  let next = defaults
  try {
    const stored = localStorage.getItem(PREFERENCES_KEY)
    if (stored) next = parsePreferences(stored)
  } catch { /* unreadable or invalid: keep the defaults */ }
  try {
    const theme = localStorage.getItem(THEME_KEY)
    if (theme && ['dark', 'light', 'system'].includes(theme)) next = { ...next, theme }
  } catch { /* storage unavailable */ }
  return next
}

function write(preferences: Preferences): void {
  try {
    localStorage.setItem(PREFERENCES_KEY, serializePreferences(preferences))
    localStorage.setItem(THEME_KEY, preferences.theme)
  } catch { /* storage full or unavailable: the choice lasts for this visit */ }
}

interface PreferencesStore {
  preferences: Preferences
  hydrate: () => void
  update: <K extends keyof Preferences>(key: K, value: Preferences[K]) => void
  replace: (preferences: Preferences) => void
}

export const usePreferences = create<PreferencesStore>((set, get) => ({
  preferences: defaults,
  hydrate: () => { const preferences = read(); applyPreferences(preferences); set({ preferences }) },
  update: (key, value) => get().replace({ ...get().preferences, [key]: value }),
  replace: (preferences) => { applyPreferences(preferences); write(preferences); set({ preferences }) },
}))
