'use client'

// Settings → Data & retention: evidence clip length and how long clips / events are kept (server-side, all users).
import { Fragment, useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError, useCan } from '@/lib/services/auth'
import { ExportDialog } from '@/components/events/ExportDialog'
import { presetRange } from '@/lib/services/export'
import { evidenceService, type EvidenceSettings } from '@/lib/services/evidence'

const DEFAULT_EVENT_DAYS = 183
const FIELDS: { key: keyof EvidenceSettings; title: string; help: string; unit: string; min: number; max: number; step: number }[] = [
  { key: 'clip_s', title: 'Clip length around each event', help: 'Seconds recorded before AND after the alert (clip = twice this)', unit: 's', min: 3, max: 60, step: 1 },
  { key: 'clips_days', title: 'Keep clips', help: 'Older clips are deleted; the event and its snapshot stay', unit: 'days', min: 1, max: 365, step: 1 },
  { key: 'events_days', title: 'Keep events', help: 'Kept 6 months (183 days) by default. Older events are deleted with their snapshots and clips', unit: 'days', min: 1, max: 3650, step: 1 },
  { key: 'min_free_gb', title: 'Stop recording below', help: 'Free disk space at which clip recording pauses (snapshots continue)', unit: 'GB', min: 0.2, max: 1000, step: 0.5 },
]

export function EvidenceSettingsPanel() {
  const qc = useQueryClient()
  const canEdit = useCan('admin')
  const q = useQuery({ queryKey: ['evidence-settings'], queryFn: evidenceService.get, refetchInterval: 30_000 })
  const [draft, setDraft] = useState<EvidenceSettings | null>(null)
  const [exporting, setExporting] = useState(false)
  const canExport = useCan('operator')
  useEffect(() => { if (q.data && !draft) setDraft(q.data.settings) }, [q.data, draft])
  const save = useMutation({ mutationFn: evidenceService.save, onSuccess: (s) => { qc.setQueryData(['evidence-settings'], s); setDraft(s.settings) } })
  if (q.error) return <p className="ops-error-text">Could not load the evidence settings.</p>
  if (!q.data || !draft) return <p className="ops-panel-note">Loading…</p>
  const s = q.data
  const dirty = JSON.stringify(draft) !== JSON.stringify(s.settings)
  const err = save.error instanceof ApiError ? Object.values(save.error.fields)[0] ?? save.error.message : null
  return <>
    {FIELDS.map((f) => <Fragment key={f.key}><div className="ops-setting-row">
      <div className="ops-setting-copy"><b>{f.title}</b><small>{f.help}</small></div>
      <div className="ops-setting-control"><div className="ops-range">
        <input type="number" aria-label={f.title} min={f.min} max={f.max} step={f.step} value={draft[f.key]} disabled={!canEdit}
          onChange={(e) => setDraft({ ...draft, [f.key]: Number(e.target.value) })} className="evidence-num" />
        <output>{f.unit}</output></div></div>
    </div>
      {f.key === 'events_days' && draft.events_days < DEFAULT_EVENT_DAYS && <small className="ops-panel-note" role="note" style={{ display: 'block', paddingBottom: 8 }}>Below the 6-month default ({DEFAULT_EVENT_DAYS} days): events older than {draft.events_days} days are deleted, so they cannot be reported or exported later.</small>}
    </Fragment>)}
    <div className="ops-info-card"><b>Evidence recording</b>
      <p>{s.disk_low ? `Paused: only ${s.free_gb} GB free (minimum ${s.settings.min_free_gb} GB). Snapshots continue.`
        : `${s.recording_paths.length} camera${s.recording_paths.length === 1 ? '' : 's'} recording (cameras in a running analysis) · ${s.free_gb} GB free.`}
        {s.last_retention.at ? ` Last clean-up ${new Date(s.last_retention.at).toLocaleString()}: ${s.last_retention.events_removed ?? 0} events, ${s.last_retention.clips_removed ?? 0} clips removed.` : ''}</p>
      {canEdit ? <button type="button" className="ops-secondary-button" disabled={!dirty || save.isPending} onClick={() => save.mutate(draft)}>{save.isPending ? 'Saving…' : 'Save retention settings'}</button>
        : <p>Only administrators can change these settings.</p>}
      {err && <span className="ops-error-text">{err}</span>}
    </div>
    <div className="ops-info-card"><b>Export event history</b><p>Download events (CSV, snapshots and optionally clips) for a date range.</p>
      <button type="button" className="ops-secondary-button" disabled={!canExport} title={canExport ? undefined : 'Requires the Operator role'} onClick={() => setExporting(true)}>Export events…</button></div>
    <ExportDialog open={exporting} onClose={() => setExporting(false)} initialRange={presetRange('thisMonth', new Date())} />
  </>
}
