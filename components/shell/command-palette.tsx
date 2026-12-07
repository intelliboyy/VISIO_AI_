'use client'

// ⌘K: jump to a camera or a page. ↑↓ move, Enter opens, Esc closes.
import { usePathname, useRouter } from 'next/navigation'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Camera, Search } from 'lucide-react'
import { useDialog } from '@/components/ui/use-dismiss'
import { NAV_GROUPS, normalizePath } from '@/lib/navigation'
import { hasRole, useMe } from '@/lib/services/auth'
import { useCameraStore } from '@/lib/stores/camera-store'
import { useUi } from '@/lib/stores/ui-store'

const CAMERA_LIMIT = 6

export function CommandPalette() {
  const router = useRouter()
  const path = normalizePath(usePathname())
  const me = useMe()
  const set = useUi((s) => s.set)
  const cameras = useCameraStore((s) => s.cameras)
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const list = useRef<HTMLDivElement>(null)
  const close = () => set({ paletteOpen: false })
  useDialog(close)

  const results = useMemo(() => {
    const q = query.trim().toLowerCase()
    const cams = cameras.filter((c) => !q || `${c.id} ${c.name} ${c.area}`.toLowerCase().includes(q)).slice(0, CAMERA_LIMIT).map((c) => ({
      key: c.id, section: 'CAMERAS', title: c.name, detail: [c.id, c.area].filter(Boolean).join(' · '), status: c.status as string | null, icon: Camera,
      run: () => { if (path === '/') set({ drawerCameraId: c.id }); else router.push(`/monitor?focus=${encodeURIComponent(c.id)}`) },
    }))
    const pages = NAV_GROUPS.flatMap((g) => g.items.filter((i) => !i.role || !me || hasRole(me, i.role)).map((i) => ({ item: i, group: g.name })))
      .filter(({ item, group }) => !q || `${item.label} ${group}`.toLowerCase().includes(q))
      .map(({ item, group }) => ({ key: item.href, section: 'GO TO', title: item.label, detail: group, status: null, icon: item.icon, run: () => router.push(item.href) }))
    return [...cams, ...pages]
  }, [cameras, me, path, query, router, set])

  useEffect(() => setActive(0), [query])
  useEffect(() => { list.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' }) }, [active])
  const open = (index: number) => { const hit = results[index]; if (!hit) return; close(); hit.run() }

  return <div className="modal-backdrop" onClick={close}>
    <div className="command-modal" role="dialog" aria-modal="true" aria-label="Search cameras and pages" onClick={(e) => e.stopPropagation()}>
      <div className="search-field"><Search size={17} />
        <input autoFocus role="combobox" aria-expanded="true" aria-controls="command-results" aria-label="Search cameras and pages" placeholder="Search cameras and pages" value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'ArrowDown') { e.preventDefault(); setActive((i) => Math.min(results.length - 1, i + 1)) }
            else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((i) => Math.max(0, i - 1)) }
            else if (e.key === 'Enter') { e.preventDefault(); open(active) }
          }} /><kbd>ESC</kbd></div>
      <div className="command-section" id="command-results" role="listbox" ref={list}>
        {results.map((r, index) => <div key={r.key}>
          {r.section !== results[index - 1]?.section && <span className="command-label">{r.section}</span>}
          <button type="button" role="option" aria-selected={index === active} onMouseMove={() => setActive(index)} onClick={() => open(index)}>
            <r.icon size={15} /><span>{r.title}<small>{r.detail}</small></span>{r.status && <i className={`status-led ${r.status}`} />}
          </button>
        </div>)}
        {!results.length && <p className="command-empty">Nothing matches “{query}”.</p>}
      </div>
      <div className="command-hint"><span><kbd>↵</kbd> Open</span><span><kbd>↑↓</kbd> Navigate</span><span><kbd>ESC</kbd> Close</span></div>
    </div>
  </div>
}
