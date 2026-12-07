'use client'

// The one layout around every page: top bar, sidebar (drawer on phones), scrolling content and status bar.
// It stays mounted across navigation, so health polling, notifications and preferences survive page changes.
import dynamic from 'next/dynamic'
import { usePathname } from 'next/navigation'
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { CircleHelp, X } from 'lucide-react'
import { Sidebar } from '@/components/shell/sidebar'
import { StatusBar } from '@/components/shell/status-bar'
import { Topbar } from '@/components/shell/topbar'
import { dialogOpen, isTypingTarget, useDismiss } from '@/components/ui/use-dismiss'
import { currentPage, normalizePath } from '@/lib/navigation'
import { applyPreferences, isDarkTheme, usePreferences } from '@/lib/stores/preferences-store'
import { useUi } from '@/lib/stores/ui-store'
import { useWallStore } from '@/lib/stores/wall-store'
import './shell.css'

const CommandPalette = dynamic(() => import('@/components/shell/command-palette').then((m) => m.CommandPalette), { ssr: false })
const SettingsDialog = dynamic(() => import('@/components/settings-dialog').then((m) => m.SettingsDialog), { ssr: false })

const SHORTCUTS: [string, string][] = [['⌘ / Ctrl + K', 'Search cameras and pages (on the live wall: filter the wall)'], ['T', 'Switch dark / light theme'], ['[', 'Collapse or expand the sidebar'], ['W', 'Live wall: kiosk mode'], ['← →', 'Live wall: previous / next page or camera'], ['Esc', 'Close the open dialog or panel']]

function ShortcutHelp() {
  const [open, setOpen] = useState(false)
  const ref = useDismiss<HTMLDivElement>(open, () => setOpen(false))
  return <div ref={ref} className="help-anchor">
    <button type="button" className="help-button" aria-label="Keyboard shortcuts" aria-expanded={open} onClick={() => setOpen(!open)}><CircleHelp size={16} /></button>
    {open && <div className="help-panel" role="dialog" aria-label="Keyboard shortcuts"><header><b>Keyboard shortcuts</b><button type="button" className="icon-button-small" aria-label="Close" onClick={() => setOpen(false)}><X size={14} /></button></header>
      <dl>{SHORTCUTS.map(([keys, what]) => <div key={keys}><dt><kbd>{keys}</kbd></dt><dd>{what}</dd></div>)}</dl></div>}
  </div>
}

export default function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname()
  const path = normalizePath(pathname)
  const set = useUi((s) => s.set)
  const collapsed = useUi((s) => s.collapsed)
  const navOpen = useUi((s) => s.navOpen)
  const paletteOpen = useUi((s) => s.paletteOpen)
  const settingsOpen = useUi((s) => s.settingsOpen)
  const hydrate = usePreferences((s) => s.hydrate)
  const budget = usePreferences((s) => s.preferences.cameraBudget)
  const [hash, setHash] = useState('')
  const content = useRef<HTMLElement>(null)

  useEffect(() => {
    hydrate()
    try { if (localStorage.getItem('sentinel-sidebar') === 'collapsed') set({ collapsed: true }) } catch { /* default: open */ }
    const system = window.matchMedia('(prefers-color-scheme: dark)')
    const follow = () => { const { preferences } = usePreferences.getState(); if (preferences.theme === 'system') applyPreferences(preferences) }
    system.addEventListener('change', follow)
    const syncHash = () => setHash(window.location.hash)
    window.addEventListener('hashchange', syncHash)
    window.addEventListener('popstate', syncHash)
    return () => { system.removeEventListener('change', follow); window.removeEventListener('hashchange', syncHash); window.removeEventListener('popstate', syncHash) }
  }, [hydrate, set])

  // The live-stream budget is one value: the live wall owns it, Settings edits it, the dashboard reads it.
  const wallBudget = useWallStore((s) => s.budget)
  useEffect(() => {
    const prefs = usePreferences.getState()
    if (wallBudget <= 25 && prefs.preferences.cameraBudget !== wallBudget) usePreferences.setState({ preferences: { ...prefs.preferences, cameraBudget: wallBudget } })
  }, [wallBudget, budget])

  // New page: close transient UI and start at the top (the content area, not the window, scrolls).
  useEffect(() => {
    set({ navOpen: false, paletteOpen: false, drawerCameraId: null })
    setHash(window.location.hash)
    if (!window.location.hash) content.current?.scrollTo(0, 0)
  }, [path, set])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        if (path === '/monitor') return                                          // the wall focuses its own search
        event.preventDefault(); set({ paletteOpen: true }); return
      }
      if (event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented || isTypingTarget(event.target)) return
      if (event.key === 'Escape') { set({ navOpen: false, drawerCameraId: null }); return }
      if (dialogOpen()) return
      if (event.key.toLowerCase() === 't') { const p = usePreferences.getState(); p.update('theme', isDarkTheme(p.preferences.theme) ? 'light' : 'dark') }
      else if (event.key === '[') set({ collapsed: !useUi.getState().collapsed })
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [path, set])

  const page = currentPage(pathname, hash)
  const navigate = useCallback((href: string) => { set({ navOpen: false }); setHash(href.includes('#') ? href.slice(href.indexOf('#')) : '') }, [set])
  const closeSettings = useCallback(() => set({ settingsOpen: false }), [set])
  return <div className={`vms-app${collapsed ? ' sidebar-collapsed' : ''}${navOpen ? ' nav-open' : ''}`} data-route={path}>
    <a className="skip-link" href="#content">Skip to content</a>
    <Topbar group={page.group} label={page.label} />
    <Sidebar activeHref={page.href} onNavigate={navigate} />
    {navOpen && <button type="button" className="nav-scrim" aria-label="Close navigation" onClick={() => set({ navOpen: false })} />}
    <main className="main-content" id="content" ref={content}>{children}</main>
    <StatusBar />
    {paletteOpen && <CommandPalette />}
    {settingsOpen && <SettingsDialog onClose={closeSettings} />}
    <ShortcutHelp />
  </div>
}
