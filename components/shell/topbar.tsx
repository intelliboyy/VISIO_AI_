'use client'

import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ChevronDown, ChevronLeft, ChevronRight, Command, Menu, Search, Volume2, VolumeX } from 'lucide-react'
import { BrandLogo } from '@/components/brand-logo'
import { AdminButton } from '@/components/profile-badges'
import { AiModeChip, HealthPill } from '@/components/system/system-widgets'
import { NotificationBell } from '@/components/system/notification-bell'
import { useDismiss } from '@/components/ui/use-dismiss'
import { USE_MOCK } from '@/lib/mock/cameras'
import { siteClock } from '@/lib/events/stamp'
import { siteService } from '@/lib/services/evidence'
import { usePreferences } from '@/lib/stores/preferences-store'
import { useUi } from '@/lib/stores/ui-store'

/** Site clock. Its own component so the one-second tick re-renders nothing else. */
function Clock() {
  const preferred = usePreferences((s) => s.preferences.timezone)
  const site = useQuery({ queryKey: ['site-settings'], queryFn: siteService.get, enabled: !USE_MOCK, staleTime: 60_000 })
  const real = !USE_MOCK && site.data?.timezone ? site.data : null                     // real mode: the SITE zone, not the browser's or a preference
  const [now, setNow] = useState<Date | null>(null)                                    // set after mount: avoids SSR/client clock mismatch
  useEffect(() => {
    setNow(new Date())
    const timer = window.setInterval(() => setNow(new Date()), 1000)
    return () => window.clearInterval(timer)
  }, [])
  const clock = now ? siteClock(now, real ? real.timezone : preferred, real?.utc_offset, real?.tz_abbr) : null
  return <div className="clock"><span>{clock?.time ?? '--:--:--'}</span><small>{clock ? clock.zone : real?.tz_abbr ?? preferred}</small></div>
}

function ThemeMenu() {
  const theme = usePreferences((s) => s.preferences.theme)
  const update = usePreferences((s) => s.update)
  const [open, setOpen] = useState(false)
  const ref = useDismiss<HTMLDivElement>(open, () => setOpen(false))
  return <div className="popover-anchor" ref={ref}>
    <button type="button" className="icon-button" aria-label="Change theme" aria-expanded={open} title="Theme (T)" onClick={() => setOpen(!open)}><span className="theme-glyph">◐</span></button>
    {open && <div className="popover theme-menu">{['Dark', 'Light', 'System'].map((option) => { const value = option.toLowerCase(); return <button type="button" key={option} aria-pressed={theme === value} className={theme === value ? 'selected' : ''} onClick={() => { update('theme', value); setOpen(false) }}>{option}<span>{theme === value ? '✓' : ''}</span></button> })}</div>}
  </div>
}

export function Topbar({ group, label }: { group: string; label: string }) {
  const router = useRouter()
  const set = useUi((s) => s.set)
  const collapsed = useUi((s) => s.collapsed)
  const navOpen = useUi((s) => s.navOpen)
  const muted = usePreferences((s) => s.preferences.muteAlarms)
  const update = usePreferences((s) => s.update)
  const toggleCollapsed = () => {
    set({ collapsed: !collapsed })
    try { localStorage.setItem('sentinel-sidebar', collapsed ? 'open' : 'collapsed') } catch { /* not persisted */ }
  }
  return <header className="topbar">
    <button type="button" className="icon-button sidebar-trigger" aria-label="Toggle sidebar" title="Toggle sidebar ([)" onClick={toggleCollapsed}><ChevronLeft size={17} /></button>
    <button type="button" className="icon-button nav-trigger" aria-label="Open navigation" aria-expanded={navOpen} onClick={() => set({ navOpen: !navOpen })}><Menu size={18} /></button>
    <Link href="/" className="brand-mark" aria-label="Visio-IT VMS — dashboard"><BrandLogo size={24} decorative /><span aria-hidden="true">Visio-IT <b>VMS</b></span></Link>
    <div className="top-divider" />
    <div className="breadcrumbs"><span>{group}</span><ChevronRight size={13} /><b>{label}</b></div>
    <button type="button" className="command-trigger" aria-label="Search cameras and pages" onClick={() => set({ paletteOpen: true })}><Search size={15} /><span>Search cameras and pages</span><kbd><Command size={10} /> K</kbd></button>
    <AiModeChip />
    <div className="top-spacer" />
    <Clock />
    <HealthPill onClick={() => router.push('/system')} />
    <button type="button" className={`icon-button ${muted ? 'is-muted' : ''}`} aria-label={muted ? 'Unmute alarms' : 'Mute alarms'} aria-pressed={muted} onClick={() => update('muteAlarms', !muted)}>{muted ? <VolumeX size={17} /> : <Volume2 size={17} />}</button>
    <NotificationBell muted={muted} />
    <ThemeMenu />
    <AdminButton className="user-button"><ChevronDown size={13} /></AdminButton>
  </header>
}
