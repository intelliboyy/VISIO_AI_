'use client'

// Stacked bar chart of events per bucket (hour / day / week in the site zone), one bar per bucket, drawn with plain HTML/CSS.
// Each bar is a button (keyboard focusable) labelled "<date>: N events"; selecting one narrows the list below it.
import { useState } from 'react'
import { SEVERITIES, bucketLabel, bucketTitle, type Severity, type Timeline } from '@/lib/services/export'

const COLORS: Record<Severity, string> = { critical: 'var(--red)', high: 'var(--warning)', medium: 'var(--accent)', low: 'var(--good)', info: 'var(--text-faint)' }
const CHART_H = 180
const plural = (n: number) => `${n} event${n === 1 ? '' : 's'}`

export function EventTimeline({ data, selected, onSelect }: { data: Timeline; selected: number | null; onSelect: (index: number | null) => void }) {
  const [hover, setHover] = useState<number | null>(null)
  const max = Math.max(1, ...data.buckets.map((b) => b.count))
  const every = Math.max(1, Math.ceil(data.buckets.length / 12))       // label every n-th bar so the axis stays readable
  const shown = hover ?? selected
  const tip = shown !== null ? data.buckets[shown] : null
  const totals = SEVERITIES.map((s) => ({ s, n: data.buckets.reduce((a, b) => a + (b.by_severity[s] ?? 0), 0) }))
  return <div className="timeline" style={{ padding: '14px 16px' }}>
    <div style={{ minHeight: 34, fontSize: 11, color: 'var(--text-muted)' }} aria-live="polite">
      {tip ? <><b style={{ color: 'var(--text)' }}>{bucketTitle(data.bucket, tip.start_local)}</b> · {plural(tip.count)}
        {SEVERITIES.filter((s) => tip.by_severity[s] > 0).map((s) => <span key={s} style={{ marginLeft: 10 }}><i style={{ display: 'inline-block', width: 8, height: 8, borderRadius: 2, background: COLORS[s], marginRight: 4 }} />{s} {tip.by_severity[s]}</span>)}</>
        : <>{plural(data.total)} in {data.buckets.length} {data.bucket === 'day' ? 'days' : data.bucket === 'hour' ? 'hours' : 'weeks'} · times in {data.tz}</>}
    </div>
    <div role="group" aria-label={`Events per ${data.bucket}, ${data.tz}`} style={{ display: 'flex', alignItems: 'flex-end', gap: data.buckets.length > 100 ? 1 : 3, height: CHART_H, borderBottom: '1px solid var(--border)' }}>
      {data.buckets.map((b, i) => <button key={b.start_utc} type="button" aria-label={`${bucketTitle(data.bucket, b.start_local)}: ${plural(b.count)}`} aria-pressed={selected === i}
        onClick={() => onSelect(selected === i ? null : i)} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)} onFocus={() => setHover(i)} onBlur={() => setHover(null)}
        style={{ flex: '1 1 0', minWidth: 2, height: '100%', padding: 0, border: 0, background: selected === i ? 'var(--accent-soft)' : 'transparent', display: 'flex', flexDirection: 'column', justifyContent: 'flex-end', cursor: 'pointer', borderRadius: 2 }}>
        {SEVERITIES.map((s) => { const n = b.by_severity[s] ?? 0; return n > 0 ? <span key={s} style={{ display: 'block', width: '100%', height: `${(n / max) * 100}%`, minHeight: 2, background: COLORS[s], opacity: selected === null || selected === i ? 1 : 0.45 }} /> : null })}
      </button>)}
    </div>
    <div aria-hidden="true" style={{ display: 'flex', gap: data.buckets.length > 100 ? 1 : 3, marginTop: 5, fontSize: 9, color: 'var(--text-faint)' }}>
      {data.buckets.map((b, i) => <span key={b.start_utc} style={{ flex: '1 1 0', minWidth: 2, overflow: 'visible', whiteSpace: 'nowrap', textAlign: 'left' }}>{i % every === 0 ? bucketLabel(data.bucket, b.start_local) : ''}</span>)}
    </div>
    <div className="timeline-totals" style={{ display: 'flex', flexWrap: 'wrap', gap: 14, marginTop: 12, fontSize: 10, color: 'var(--text-muted)' }}>
      <b style={{ color: 'var(--text)' }}>Total {data.total.toLocaleString()}</b>
      {totals.map(({ s, n }) => <span key={s}><i style={{ display: 'inline-block', width: 8, height: 8, borderRadius: 2, background: COLORS[s], marginRight: 5 }} />{s} {n.toLocaleString()}</span>)}
    </div>
  </div>
}
