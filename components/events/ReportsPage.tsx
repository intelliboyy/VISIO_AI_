'use client'

// Reports: event history (6 months) as a timeline + paged event list, with the export dialog.
// Backend: GET /events/timeline, /events (from/to instants), /events/export*.
import { useMemo, useState } from 'react'
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { Download } from 'lucide-react'
import { EventTimeline } from '@/components/events/EventTimeline'
import { ExportDialog } from '@/components/events/ExportDialog'
import { useEvidence } from '@/lib/stores/evidence-store'
import { USE_MOCK } from '@/lib/mock/cameras'
import { cameraService } from '@/lib/services/cameras'
import { eventTitle } from '@/lib/services/analytics'
import { eventStamp } from '@/lib/events/stamp'
import { SEVERITIES, historyService, inclusiveEnd, lastMonths, monthRange, presetRange, type DateRange, type EventFilters, type RangePreset } from '@/lib/services/export'
import { siteService } from '@/lib/services/evidence'
import { departmentsService, useCan } from '@/lib/services/auth'

const PRESETS: [RangePreset, string][] = [['today', 'Today'], ['last7', 'Last 7 days'], ['thisMonth', 'This month'], ['lastMonth', 'Last month'], ['last6Months', 'Last 6 months']]
const STATUSES = ['new', 'acknowledged', 'resolved', 'false_positive']
const one = (v: string) => (v ? [v] : undefined)

export function ReportsPage() {
  const canExport = useCan('operator')
  const isAdmin = useCan('admin') && !USE_MOCK
  const departments = useQuery({ queryKey: ['departments'], queryFn: departmentsService.list, enabled: isAdmin })
  const site = useQuery({ queryKey: ['site-settings'], queryFn: siteService.get, enabled: !USE_MOCK, staleTime: 60_000 })
  const tz = site.data?.timezone
  const [range, setRange] = useState<DateRange>(() => presetRange('last7', new Date(), undefined))
  const [filters, setFilters] = useState<EventFilters>({})
  const [bucket, setBucket] = useState<number | null>(null)
  const [exporting, setExporting] = useState(false)
  const cams = useQuery({ queryKey: ['report-cameras'], queryFn: cameraService.list, enabled: !USE_MOCK })
  const timeline = useQuery({ queryKey: ['timeline', range, filters], queryFn: ({ signal }) => historyService.timeline(range, filters, 'auto', signal), enabled: !USE_MOCK && range.from <= range.to && !!range.from && !!range.to })
  const tl = timeline.data
  const selected = tl && bucket !== null && bucket < tl.buckets.length ? bucket : null
  const span = useMemo(() => {
    if (!tl) return null
    if (selected === null) return { since: tl.from_utc, until: inclusiveEnd(tl.to_utc) }
    const end = tl.buckets[selected + 1]?.start_utc ?? tl.to_utc
    return { since: tl.buckets[selected].start_utc, until: inclusiveEnd(end) }
  }, [tl, selected])
  const list = useInfiniteQuery({
    queryKey: ["report-events", span, filters], enabled: !!span, initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => historyService.events(span!.since, span!.until, filters, pageParam),
    getNextPageParam: (last) => last.next_cursor,
  })
  const types = useMemo(() => [...new Set([...(tl?.buckets ?? []).flatMap((b) => Object.keys(b.by_type)), ...(filters.type ?? [])])].sort(), [tl, filters.type])
  const items = list.data?.pages.flatMap((p) => p.items) ?? []
  const change = (r: DateRange) => { setRange(r); setBucket(null) }
  const refilter = (f: EventFilters) => { setFilters(f); setBucket(null) }
  const months = lastMonths(new Date(), tz)
  return <div className="ops-page">
    <div className="ops-page-header"><div><span className="ops-eyebrow">ANALYTICS · HISTORY</span><h1>Reports</h1><p>Event history for the last 6 months: when it happened, where, and how severe.</p></div>
      <div className="ops-page-actions"><button type="button" className="ops-primary-button" disabled={USE_MOCK || !canExport} title={USE_MOCK ? 'Needs the backend' : !canExport ? 'Requires the Operator role' : undefined} onClick={() => setExporting(true)}><Download aria-hidden="true" />Export…</button></div></div>
    {USE_MOCK ? <p className="ops-inline-status" role="status">Reports need the backend: demo mode keeps no event history.</p> : <>
      <section className="ops-panel" style={{ marginBottom: 14 }}>
        <div className="ops-toolbar" style={{ flexWrap: 'wrap' }}>
          <label style={{ display: 'grid', gap: 3, fontSize: 9 }}>From<input type="date" aria-label="From date" value={range.from} max={range.to || undefined} onChange={(e) => change({ ...range, from: e.target.value })} /></label>
          <label style={{ display: 'grid', gap: 3, fontSize: 9 }}>To<input type="date" aria-label="To date" value={range.to} min={range.from || undefined} onChange={(e) => change({ ...range, to: e.target.value })} /></label>
          <label style={{ display: 'grid', gap: 3, fontSize: 9 }}>Month<select aria-label="Month" value="" onChange={(e) => e.target.value && change(monthRange(e.target.value))}><option value="">Pick…</option>{months.map((m) => <option key={m} value={m}>{m}</option>)}</select></label>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>{PRESETS.map(([k, label]) => <button key={k} type="button" className="ops-secondary-button" style={{ minHeight: 28 }} onClick={() => change(presetRange(k, new Date(), tz))}>{label}</button>)}</div>
        </div>
        <div className="ops-toolbar" style={{ flexWrap: 'wrap', minHeight: 52 }}>
          <label className="ops-select-wrap"><select aria-label="Camera" value={filters.camera_id?.[0] ?? ''} onChange={(e) => refilter({ ...filters, camera_id: one(e.target.value) })}><option value="">All cameras</option>{(cams.data ?? []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
          <label className="ops-select-wrap"><select aria-label="Event type" value={filters.type?.[0] ?? ''} onChange={(e) => refilter({ ...filters, type: one(e.target.value) })}><option value="">All types</option>{types.map((t) => <option key={t} value={t}>{eventTitle(t)}</option>)}</select></label>
          <label className="ops-select-wrap"><select aria-label="Severity" value={filters.severity?.[0] ?? ''} onChange={(e) => refilter({ ...filters, severity: one(e.target.value) })}><option value="">All severities</option>{SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}</select></label>
          {isAdmin && <label className="ops-select-wrap"><select aria-label="Department" value={filters.department ?? ''} onChange={(e) => refilter({ ...filters, department: e.target.value || undefined })}><option value="">All departments</option>{(departments.data?.items ?? []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}</select></label>}
          <label className="ops-select-wrap"><select aria-label="Status" value={filters.status?.[0] ?? ''} onChange={(e) => refilter({ ...filters, status: one(e.target.value) })}><option value="">All statuses</option>{STATUSES.map((s) => <option key={s} value={s}>{s.replace('_', ' ')}</option>)}</select></label>
        </div>
      </section>
      <section className="ops-panel" style={{ marginBottom: 14 }} aria-label="Events over time">
        <div className="ops-panel-heading"><div><h2>Events over time</h2><p>{tl ? `${tl.from} → ${tl.to} · one bar per ${tl.bucket} · ${tl.tz}` : 'Loading…'}</p></div>
          {selected !== null && <button type="button" className="ops-secondary-button" onClick={() => setBucket(null)}>Clear selection</button>}</div>
        {timeline.isError ? <div className="ops-empty" role="alert"><b>Could not load the timeline</b><span>{(timeline.error as Error).message}</span></div>
          : timeline.isLoading || !tl ? <div className="ops-empty" role="status">Loading…</div>
            : tl.total === 0 ? <div className="ops-empty"><b>No events in this range</b><span>Try a wider range or clear the filters.</span></div>
              : <EventTimeline data={tl} selected={selected} onSelect={setBucket} />}
      </section>
      <section className="ops-panel" aria-label="Events">
        <div className="ops-panel-heading"><div><h2>Events</h2><p>{selected !== null && tl ? `Only ${tl.buckets[selected].start_local.slice(0, 16).replace('T', ' ')} · ${tl.buckets[selected].count} in this ${tl.bucket}` : 'Newest first'}</p></div></div>
        {list.isError ? <div className="ops-empty" role="alert"><b>Could not load events</b><span>{(list.error as Error).message}</span></div>
          : list.isLoading || !span ? <div className="ops-empty" role="status">Loading…</div>
            : items.length === 0 ? <div className="ops-empty"><b>No events</b></div>
              : <div className="ops-table-wrap"><table className="ops-table"><thead><tr><th>Snapshot</th><th>When (site time)</th><th>Camera</th><th>Type</th><th>Severity</th><th>Status</th></tr></thead>
                <tbody>{items.map((e) => <tr key={e.id}>
                  <td>{e.snapshot_url ? <EventThumb id={e.id} url={e.snapshot_url} /> : '—'}</td>
                  <td>{eventStamp(e)}<small>{e.id}</small></td><td>{e.camera_id}</td><td>{eventTitle(e.type)}</td>
                  <td><span className={`evidence-sev sev-${e.severity}`}>{e.severity}</span></td><td>{e.status.replace('_', ' ')}</td></tr>)}</tbody></table></div>}
        {list.hasNextPage && <div className="ops-panel-footer"><span>{items.length} shown</span><button type="button" className="ops-secondary-button" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>{list.isFetchingNextPage ? 'Loading…' : 'Load more'}</button></div>}
      </section>
      <ExportDialog open={exporting} onClose={() => setExporting(false)} initialRange={range} initialFilters={filters} tz={tz} />
    </>}
  </div>
}

function EventThumb({ id, url }: { id: string; url: string }) {
  const open = useEvidence((s) => s.open)
  return <button type="button" onClick={() => open(id)} aria-label={`Open evidence for ${id}`} style={{ border: 0, padding: 0, background: 'transparent', cursor: 'pointer' }}>
    {/* eslint-disable-next-line @next/next/no-img-element */}
    <img src={url} alt="" loading="lazy" width={72} height={44} style={{ objectFit: 'cover', borderRadius: 4, display: 'block', background: 'var(--surface-2)' }} /></button>
}
