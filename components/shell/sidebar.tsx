'use client'

import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { MoreHorizontal, Settings } from 'lucide-react'
import { useMemo } from 'react'
import { AdminAvatar, AdminName, OrgInitial, OrgName, RoleLabel } from '@/components/profile-badges'
import { SidebarResources } from '@/components/system/system-widgets'
import { USE_MOCK } from '@/lib/mock/cameras'
import { NAV_GROUPS } from '@/lib/navigation'
import { hasRole, useMe } from '@/lib/services/auth'
import { useCameraStore } from '@/lib/stores/camera-store'
import { useProfileDialog } from '@/lib/services/profile'
import { useUi } from '@/lib/stores/ui-store'

function SiteSummary() {
  const cameras = useCameraStore((s) => s.cameras)
  const areas = useMemo(() => new Set(cameras.map((c) => c.area).filter(Boolean)).size, [cameras])
  return <small><i />{areas ? `All sites · ${areas} location${areas === 1 ? '' : 's'}` : 'All sites'}</small>
}

export function Sidebar({ activeHref, onNavigate }: { activeHref: string | null; onNavigate: (href: string) => void }) {
  const me = useMe()                                        // null: sign-in off or mock → every item
  const collapsed = useUi((s) => s.collapsed)
  const set = useUi((s) => s.set)
  const openProfile = useProfileDialog((s) => s.setOpen)
  const router = useRouter()
  return <aside className="sidebar" aria-label="Main navigation">
    <div className="site-selector"><span className="site-icon"><OrgInitial /></span><span className="site-text"><b><OrgName /></b><SiteSummary /></span></div>
    <nav className="nav-scroll">{NAV_GROUPS.map((group) => <section className="nav-group" key={group.name}><h2>{group.name.toUpperCase()}</h2>
      {group.items.filter((item) => !item.role || !me || hasRole(me, item.role)).map((item) => <Link key={item.label} href={item.href} onClick={() => onNavigate(item.href)}
        prefetch={false} onPointerEnter={() => router.prefetch(item.href)} onFocus={() => router.prefetch(item.href)}     // fetch a page when it is about to be opened, not all of them at start
        className={`nav-item ${activeHref === item.href ? 'active' : ''}`} aria-label={item.label} aria-current={activeHref === item.href ? 'page' : undefined} title={collapsed ? item.label : undefined}>
        <item.icon size={17} strokeWidth={1.8} /><span>{item.label}</span>{USE_MOCK && item.label === 'Events' && <i className="nav-count">12</i>}
      </Link>)}
      {group.name === 'System' && <button type="button" className="nav-item" aria-label="Settings" title={collapsed ? 'Settings' : undefined} onClick={() => set({ settingsOpen: true, navOpen: false })}><Settings size={17} strokeWidth={1.8} /><span>Settings</span></button>}
    </section>)}</nav>
    <div className="sidebar-bottom"><SidebarResources /><div className="sidebar-profile"><AdminAvatar className="avatar" /><span className="sidebar-profile-text"><b><AdminName /></b><small><RoleLabel /></small></span>
      <button type="button" className="icon-button-small sidebar-account" aria-label="Account menu" title="Your account" onClick={() => openProfile(true)}><MoreHorizontal size={17} /></button></div></div>
  </aside>
}
