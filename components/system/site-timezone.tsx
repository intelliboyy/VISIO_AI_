'use client'

// Site time zone panel: the zone every new event is stamped with (local date + time next to the UTC `ts`).
// Shown under Settings → Time & region. Existing events keep the stamp they were created with. Backend: GET/PUT /api/v1/settings/site (admin to change).
import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { siteService } from '@/lib/services/evidence'
import { useCan } from '@/lib/services/auth'

export function SiteTimezone() {
  const qc = useQueryClient()
  const canEdit = useCan('admin')
  const site = useQuery({ queryKey: ['site-settings'], queryFn: siteService.get })
  const zones = useMemo(() => {
    try { return (Intl as unknown as { supportedValuesOf: (k: string) => string[] }).supportedValuesOf('timeZone') } catch { return [] }
  }, [])
  const [choice, setChoice] = useState('')
  const [error, setError] = useState('')
  const save = useMutation({
    mutationFn: (tz: string | null) => siteService.save(tz),
    onSuccess: (data) => { setError(''); setChoice(''); qc.setQueryData(['site-settings'], data) },
    onError: (e) => setError(e instanceof Error ? e.message : 'Failed'),
  })
  const s = site.data
  const options = s && s.timezone && !zones.includes(s.timezone) ? [s.timezone, ...zones] : zones
  return <section className="ops-info-card site-timezone" aria-label="Site time zone">
    <b>Site time zone</b>
    <p>{s ? <>Events are stamped in <b>{s.timezone}</b> ({s.tz_abbr}, UTC{s.utc_offset}) — {s.source === 'setting' ? 'set by an administrator' : "this PC's zone"}.</> : site.isError ? 'Could not load the site time zone.' : 'Loading…'}</p>
    <p><small>Only new events use a changed zone; existing events keep their stamp.</small></p>
    {canEdit && s && <div className="site-timezone-row">
      <select aria-label="Time zone" value={choice || s.timezone} onChange={(e) => setChoice(e.target.value)}>
        {options.map((z) => <option key={z} value={z}>{z}</option>)}
      </select>
      <button type="button" className="ops-primary-button" disabled={save.isPending || !choice || choice === s.timezone} onClick={() => save.mutate(choice)}>Save</button>
      <button type="button" className="ops-secondary-button" disabled={save.isPending || s.source === 'system'} onClick={() => save.mutate(null)}>Use this PC&apos;s zone ({s.system_timezone})</button>
    </div>}
    {error && <p className="ops-error-text" role="alert">{error}</p>}
  </section>
}
