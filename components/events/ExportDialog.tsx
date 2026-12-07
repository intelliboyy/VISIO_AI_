'use client'

// Export events (ZIP: CSV + snapshots [+ clips], or CSV only) for a local date range. Pre-filled by the Reports page; opened from
// Reports and from Settings → Data & retention. Backend: GET /events/export/preview, export.zip, export.csv (operator+).
import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Download, X } from 'lucide-react'
import { USE_MOCK } from '@/lib/mock/cameras'
import { departmentsService, useCan } from '@/lib/services/auth'
import { formatBytes, exportUrl, historyService, lastMonths, monthRange, presetRange, rangeDays, type DateRange, type EventFilters, type RangePreset } from '@/lib/services/export'

export const PREVIEW_DEBOUNCE_MS = 400
const SHORTCUTS: [RangePreset, string][] = [['thisMonth', 'This month'], ['lastMonth', 'Last month'], ['last7', 'Last 7 days'], ['last6Months', 'Last 6 months']]
const DATE_OK = /^\d{4}-\d{2}-\d{2}$/

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value)
  useEffect(() => { const t = setTimeout(() => setV(value), ms); return () => clearTimeout(t) }, [value, ms])
  return v
}

export function ExportDialog({ open, onClose, initialRange, initialFilters, tz }: {
  open: boolean; onClose: () => void; initialRange: DateRange; initialFilters?: EventFilters; tz?: string
}) {
  const canExport = useCan('operator')
  const [range, setRange] = useState(initialRange)
  const [filters, setFilters] = useState<EventFilters>(initialFilters ?? {})
  const [clips, setClips] = useState(false)
  const isAdmin = useCan('admin') && !USE_MOCK
  const departments = useQuery({ queryKey: ['departments'], queryFn: departmentsService.list, enabled: open && isAdmin })
  useEffect(() => { if (open) { setRange(initialRange); setFilters(initialFilters ?? {}) } }, [open]) // eslint-disable-line react-hooks/exhaustive-deps — re-seed on open only
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onClose])
  const valid = DATE_OK.test(range.from) && DATE_OK.test(range.to) && range.from <= range.to
  const debounced = useDebounced({ range, filters, clips }, PREVIEW_DEBOUNCE_MS)
  const preview = useQuery({
    queryKey: ['export-preview', debounced], enabled: open && canExport && !USE_MOCK && valid && DATE_OK.test(debounced.range.from) && DATE_OK.test(debounced.range.to),
    queryFn: ({ signal }) => historyService.preview(debounced.range, debounced.filters, debounced.clips, signal), retry: false, staleTime: 0,
  })
  if (!open) return null
  const stale = debounced.range !== range || debounced.filters !== filters || debounced.clips !== clips
  const disabledReason = USE_MOCK ? 'Exporting needs the backend (demo mode has no event history).' : !canExport ? 'Exporting requires the Operator role.' : !valid ? 'Pick a valid date range.' : null
  const p = preview.data
  const blocked = disabledReason !== null || preview.isError || (!!p && p.count === 0)
  const set = (r: DateRange) => setRange(r)
  const link = (kind: 'export.zip' | 'export.csv') => exportUrl(kind, range, filters, clips)
  const linkProps = () => blocked || stale ? { 'aria-disabled': true, tabIndex: -1, onClick: (e: React.MouseEvent) => e.preventDefault() } : {}
  return <div className="modal-backdrop evidence-backdrop" role="presentation" onClick={onClose}>
    <section className="evidence-modal" role="dialog" aria-modal="true" aria-labelledby="export-title" style={{ width: 'min(560px,100%)' }} onClick={(e) => e.stopPropagation()}>
      <header className="evidence-head"><div><span className="eyebrow">EVENT HISTORY</span><h2 id="export-title">Export events</h2></div>
        <button type="button" className="ops-icon-button" aria-label="Close" onClick={onClose}><X aria-hidden="true" /></button></header>
      <div style={{ padding: '4px 20px 20px', display: 'grid', gap: 14, fontSize: 11 }}>
        {disabledReason && <p className="ops-inline-status" role="status">{disabledReason}</p>}
        <fieldset disabled={USE_MOCK || !canExport} style={{ border: 0, padding: 0, margin: 0, display: 'grid', gap: 10 }}>
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
            <label style={{ display: 'grid', gap: 4 }}>From<input type="date" value={range.from} max={range.to || undefined} onChange={(e) => set({ ...range, from: e.target.value })} /></label>
            <label style={{ display: 'grid', gap: 4 }}>To<input type="date" value={range.to} min={range.from || undefined} onChange={(e) => set({ ...range, to: e.target.value })} /></label>
            <label style={{ display: 'grid', gap: 4 }}>Month
              <select value="" onChange={(e) => e.target.value && set(monthRange(e.target.value))} aria-label="Month">
                <option value="">Pick a month…</option>{lastMonths(new Date(), tz).map((m) => <option key={m} value={m}>{m}</option>)}</select></label>
          </div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>{SHORTCUTS.map(([k, label]) => <button key={k} type="button" className="ops-secondary-button" style={{ minHeight: 28 }} onClick={() => set(presetRange(k, new Date(), tz))}>{label}</button>)}</div>
          {isAdmin && <label style={{ display: 'grid', gap: 4 }}>Department
            <select aria-label="Department" value={filters.department ?? ''} onChange={(e) => setFilters({ ...filters, department: e.target.value || undefined })}>
              <option value="">All departments</option>{(departments.data?.items ?? []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}</select></label>}
          <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}><input type="checkbox" checked={clips} onChange={(e) => setClips(e.target.checked)} />Include video clips</label>
          {clips && <p className="ops-panel-note" role="note">Clips can be large (often several MB each): the archive may take a long time to build and download.</p>}
        </fieldset>
        <div className="ops-info-card" aria-live="polite" style={{ margin: 0 }}>
          <b>Preview{valid ? ` · ${rangeDays(range)} day${rangeDays(range) === 1 ? '' : 's'}` : ''}</b>
          {USE_MOCK || !canExport ? <p>—</p> : preview.isError ? <p className="ops-error-text" role="alert">{(preview.error as Error).message}</p>
            : !p || stale || preview.isFetching ? <p>Counting…</p>
              : <p>{p.count.toLocaleString()} event{p.count === 1 ? '' : 's'} · {p.images.toLocaleString()} snapshot{p.images === 1 ? '' : 's'}{clips ? ` · ${p.clips.toLocaleString()} clip${p.clips === 1 ? '' : 's'}` : ''} · about {formatBytes(p.estimated_bytes)}{p.count === 0 ? ' · nothing to export for this range' : ''}</p>}
        </div>
        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          <a className="ops-primary-button" href={link('export.zip')} download {...linkProps()} style={blocked || stale ? { opacity: 0.5, pointerEvents: 'none' } : undefined}><Download aria-hidden="true" />Download ZIP</a>
          <a className="ops-secondary-button" href={link('export.csv')} download {...linkProps()} style={blocked || stale ? { opacity: 0.5, pointerEvents: 'none' } : undefined}>CSV only</a>
          <span className="ops-panel-note">Dates are calendar days in the site time zone{tz ? ` (${tz})` : ''}.</span>
        </div>
      </div>
    </section>
  </div>
}
