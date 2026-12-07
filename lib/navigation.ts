// The app's navigation model: sidebar, breadcrumbs and command palette all read it.
import { Activity, AlertTriangle, Building2, Camera, Download, Eye, LayoutDashboard, Map, ShieldCheck, Sparkles, UserCog, Users, Video, type LucideIcon } from 'lucide-react'
import type { Role } from '@/lib/services/auth'

export interface NavItem { label: string; href: string; icon: LucideIcon; role?: Role }
export interface NavGroup { name: string; items: NavItem[] }

export const NAV_GROUPS: NavGroup[] = [
  { name: 'Monitor', items: [{ label: 'Dashboard', href: '/', icon: LayoutDashboard }, { label: 'Live wall', href: '/monitor', icon: Video }, { label: 'Site map', href: '/map', icon: Map }] },
  { name: 'Manage', items: [{ label: 'Cameras', href: '/cameras', icon: Camera }, { label: 'Groups & sites', href: '/groups', icon: Users }] },
  { name: 'Analytics', items: [{ label: 'New analysis', href: '/analytics/new', icon: Sparkles, role: 'operator' }, { label: 'Events', href: '/#events', icon: AlertTriangle }, { label: 'Reports', href: '/reports', icon: Download }] },
  { name: 'System', items: [{ label: 'System health', href: '/system', icon: ShieldCheck }, { label: 'Audit log', href: '/audit', icon: Eye, role: 'admin' }, { label: 'Users', href: '/users', icon: UserCog, role: 'admin' }, { label: 'Departments', href: '/departments', icon: Building2, role: 'admin' }] },
]

export const SESSION_PAGE = { group: 'Analytics', label: 'Analysis session', icon: Activity }

/** "/monitor/" (static export) and "/monitor" (dev server) are the same page. */
export const normalizePath = (path: string) => path.replace(/\/+$/, '') || '/'

/** Sidebar highlight and breadcrumb for a location. `hash` includes the "#". */
export function currentPage(path: string, hash = ''): { group: string; label: string; href: string | null } {
  const p = normalizePath(path)
  if (p === '/analytics/session') return { group: SESSION_PAGE.group, label: SESSION_PAGE.label, href: null }
  if (p === '/analytics') return { group: 'Analytics', label: 'New analysis', href: '/analytics/new' }
  for (const group of NAV_GROUPS) {
    const item = group.items.find((i) => i.href === (p === '/' && hash === '#events' ? '/#events' : p))
    if (item) return { group: group.name, label: item.label, href: item.href }
  }
  return { group: 'Visio-IT VMS', label: 'Page not found', href: null }
}
