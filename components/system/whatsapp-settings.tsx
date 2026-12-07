'use client'

// Settings → WhatsApp: owner numbers that receive event alerts (photo + details) from the business WhatsApp account,
// which event types to send, a free test message, the 24-hour window per number and the recent alerts (admin only).
import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError, useCan } from '@/lib/services/auth'
import {
  MAX_RECIPIENTS, formatPhone, normalizeOwnerPhone, whatsappService, windowEndsAt,
  type WhatsAppDelivery, type WhatsAppSettings, type WhatsAppSettingsInput, type WhatsAppStatus,
} from '@/lib/services/whatsapp'

interface Row { phone: string; name: string; consent: boolean; saved: boolean }
interface Draft { enabled: boolean; rows: Row[]; event_types: string[]; api_key: string | null; business_number: string; base_url: string }

const FIELD: React.CSSProperties = { display: 'grid', gap: 4, fontSize: 11 }
const toDraft = (s: WhatsAppSettings): Draft => ({
  enabled: s.enabled, event_types: [...s.event_types], api_key: null,
  business_number: s.business_number ? formatPhone(s.business_number) : '', base_url: s.base_url,
  rows: s.recipients.map((r) => ({ phone: formatPhone(r.phone), name: r.name, consent: true, saved: true })),
})
const errorText = (e: unknown) => (e instanceof ApiError && Object.keys(e.fields).length ? Object.values(e.fields).join(' · ') : e instanceof Error ? e.message : 'Failed')
const STATUS_CLASS: Record<WhatsAppDelivery['status'], string> = { sent: 'ops-result-success', pending: '', skipped: '', fallback_queued: '', retry_queued: '', failed: 'ops-result-blocked' }
const ROUTE_LABEL: Record<NonNullable<WhatsAppDelivery['route']>, string> = { media: 'Photo (free)', text: 'Text (free)', template: 'Template', template_fallback: 'Template (fallback)' }

export function WhatsAppSettingsPanel() {
  const isAdmin = useCan('admin')
  if (!isAdmin) return <p className="ops-panel-note">Only administrators can change WhatsApp alerts.</p>
  return <Panel />
}

function Panel() {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['whatsapp-settings'], queryFn: whatsappService.get })
  const status = useQuery({ queryKey: ['whatsapp-status'], queryFn: whatsappService.status, refetchInterval: 30_000, enabled: !!q.data?.configured && (q.data?.recipients.length ?? 0) > 0 })
  const deliveries = useQuery({ queryKey: ['whatsapp-deliveries'], queryFn: () => whatsappService.deliveries(20), refetchInterval: 10_000 })
  const [draft, setDraft] = useState<Draft | null>(null)
  useEffect(() => { if (q.data && !draft) setDraft(toDraft(q.data)) }, [q.data, draft])
  const save = useMutation({
    mutationFn: whatsappService.save,
    onSuccess: (s) => { qc.setQueryData(['whatsapp-settings'], s); setDraft(toDraft(s)); void qc.invalidateQueries({ queryKey: ['whatsapp-status'] }) },
  })
  const test = useMutation({ mutationFn: whatsappService.test, onSettled: () => { void qc.invalidateQueries({ queryKey: ['whatsapp-deliveries'] }); void qc.invalidateQueries({ queryKey: ['whatsapp-status'] }) } })
  if (q.error) return <p className="ops-error-text" role="alert">Could not load the WhatsApp settings: {errorText(q.error)}</p>
  if (!q.data || !draft) return <p className="ops-panel-note">Loading…</p>
  const s = q.data
  const business = s.business_number ? formatPhone(s.business_number.replace(/^\+/, '')) : 'your business WhatsApp number'
  const setRow = (i: number, patch: Partial<Row>) => setDraft({ ...draft, rows: draft.rows.map((r, j) => (j === i ? { ...r, ...patch } : r)) })
  const rowProblem = (r: Row): string | null => (normalizeOwnerPhone(r.phone) === null ? 'Enter a mobile number, e.g. 9811122233' : !r.saved && !r.consent ? 'Tick the consent box' : null)
  const businessInvalid = draft.business_number.trim() !== '' && normalizeOwnerPhone(draft.business_number) === null
  const keyInvalid = draft.api_key !== null && draft.api_key !== '' && !/^whm_[A-Za-z0-9_-]{8,}$/.test(draft.api_key.trim())
  const invalid = draft.rows.some((r) => rowProblem(r) !== null) || businessInvalid || keyInvalid
  const toInput = (): WhatsAppSettingsInput => ({
    enabled: draft.enabled, event_types: draft.event_types, base_url: draft.base_url.trim(),
    business_number: normalizeOwnerPhone(draft.business_number) ?? '',
    ...(draft.api_key !== null ? { api_key: draft.api_key.trim() } : {}),
    recipients: draft.rows.map((r) => ({ phone: normalizeOwnerPhone(r.phone) ?? r.phone, name: r.name, ...(r.saved ? {} : { consent: r.consent }) })),
  })
  const statusOf = (phone: string): WhatsAppStatus | undefined => status.data?.find((x) => x.phone === phone)
  const groups = Array.from(new Set(s.available_types.map((t) => t.group)))
  return <>
    <div className="ops-info-card">
      <b>Sender</b>
      {s.configured
        ? <p>Alerts are sent from <b>{s.account ?? 'the business WhatsApp account'}</b>{s.business_number ? <> ({business})</> : null}: the event photo with camera, time and event type.</p>
        : <p className="ops-error-text" role="alert">WhatsApp is not connected yet: {s.problem ?? 'API key missing'}. Paste the Whatomate API key under Connection and save.</p>}
      <p>Messages are free while the owner has written to {business} within the last 24 hours. Ask each owner to send <b>Hi</b> to {business} once; any reply keeps the free window open.</p>
    </div>
    <form onSubmit={(e) => { e.preventDefault(); if (!invalid) save.mutate(toInput()) }} style={{ display: 'grid', gap: 12 }}>
      <fieldset className="ops-info-card" style={{ display: 'grid', gap: 8, margin: 0 }}>
        <legend style={{ fontSize: 12, fontWeight: 600 }}>Connection</legend>
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
          <label style={{ ...FIELD, flex: '2 1 240px' }}>Whatomate API key
            <input type="password" value={draft.api_key ?? ''} autoComplete="new-password" spellCheck={false} aria-invalid={keyInvalid}
              placeholder={s.key_source === 'settings' ? 'Saved — leave empty to keep' : s.key_source === 'server' ? 'Set on the server — paste to replace' : 'whm_…'}
              onChange={(e) => setDraft({ ...draft, api_key: e.target.value === '' ? null : e.target.value })} /></label>
          <label style={{ ...FIELD, flex: '1 1 170px' }}>Business WhatsApp number
            <input value={draft.business_number} inputMode="tel" autoComplete="off" placeholder="9800000001" aria-invalid={businessInvalid}
              onChange={(e) => setDraft({ ...draft, business_number: e.target.value })} /></label>
          {s.key_source === 'settings' && <button type="button" className="ops-secondary-button" style={{ alignSelf: 'end' }} onClick={() => setDraft({ ...draft, api_key: '' })}>Remove saved key</button>}
        </div>
        <label style={FIELD}>Server address
          <input value={draft.base_url} placeholder="https://whatsapp.oppertunity.xyz" onChange={(e) => setDraft({ ...draft, base_url: e.target.value })} /></label>
        {keyInvalid && <p className="ops-inline-status ops-inline-error">Paste the whole key; it starts with whm_.</p>}
        {businessInvalid && <p className="ops-inline-status ops-inline-error">Enter the business number, e.g. 9800000001.</p>}
        {draft.api_key === '' && s.key_source === 'settings' && <p className="ops-inline-status ops-inline-error">The saved key will be removed when you save.</p>}
        <p className="ops-panel-note">The key is stored encrypted on this computer and is never shown again or sent to the browser.</p>
      </fieldset>
      <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
        <input type="checkbox" checked={draft.enabled} onChange={(e) => setDraft({ ...draft, enabled: e.target.checked })} />Send WhatsApp alerts to the owner numbers below</label>
      <div style={{ display: 'grid', gap: 8 }}>
        <b style={{ fontSize: 12 }}>Owner numbers ({draft.rows.length}/{MAX_RECIPIENTS})</b>
        {draft.rows.length === 0 && <p className="ops-panel-note">No number yet. Add the owner&apos;s WhatsApp number.</p>}
        {draft.rows.map((r, i) => {
          const digits = normalizeOwnerPhone(r.phone)
          const st = digits && r.saved ? statusOf(digits) : undefined
          const ends = windowEndsAt(st?.last_inbound_at ?? null)
          const problem = rowProblem(r)
          return <div key={i} className="ops-info-card" style={{ display: 'grid', gap: 8 }} data-testid="whatsapp-recipient">
            <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', alignItems: 'end' }}>
              <label style={{ ...FIELD, flex: '1 1 180px' }}>WhatsApp number
                <input value={r.phone} inputMode="tel" autoComplete="off" placeholder="9811122233 or +44 7911 123456" disabled={r.saved}
                  aria-invalid={digits === null} onChange={(e) => setRow(i, { phone: e.target.value })} /></label>
              <label style={{ ...FIELD, flex: '1 1 160px' }}>Name (optional)
                <input value={r.name} maxLength={60} placeholder="Owner" onChange={(e) => setRow(i, { name: e.target.value })} /></label>
              {r.saved && digits && <button type="button" className="ops-secondary-button" disabled={test.isPending} onClick={() => test.mutate(digits)}>{test.isPending && test.variables === digits ? 'Sending…' : 'Send test'}</button>}
              <button type="button" className="ops-secondary-button" onClick={() => setDraft({ ...draft, rows: draft.rows.filter((_, j) => j !== i) })}>Remove</button>
            </div>
            {!r.saved && <label style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12 }}>
              <input type="checkbox" checked={r.consent} onChange={(e) => setRow(i, { consent: e.target.checked })} />The owner of this number agreed to receive camera alerts on WhatsApp</label>}
            {problem && r.phone !== '' && <p className="ops-inline-status ops-inline-error">{problem}</p>}
            {r.saved && st && <p className={`ops-inline-status${st.window_open ? '' : ' ops-inline-error'}`} role="status">
              {st.error ? `Status unavailable: ${st.error}`
                : st.consent === 'opted_out' ? 'This number replied STOP: no alerts are sent to it.'
                : st.window_open ? `Free alerts active${ends ? ` until ${ends.toLocaleString()}` : ''}.`
                : `Not active: send "Hi" from this number to ${business} to start free alerts.`}</p>}
            {test.data && test.variables === digits && <p className={`ops-inline-status${test.data.ok ? '' : ' ops-inline-error'}`} role="status">
              {test.data.ok ? 'Test message sent. Check WhatsApp on the phone.' : `Not sent: ${test.data.error}`}</p>}
            {test.error && test.variables === digits && <p className="ops-inline-status ops-inline-error" role="alert">{errorText(test.error)}</p>}
          </div>
        })}
        {draft.rows.length < MAX_RECIPIENTS && <div><button type="button" className="ops-secondary-button" onClick={() => setDraft({ ...draft, rows: [...draft.rows, { phone: '', name: '', consent: false, saved: false }] })}>Add number</button></div>}
      </div>
      <fieldset style={{ display: 'grid', gap: 6, border: 0, padding: 0, margin: 0 }}>
        <legend style={{ fontSize: 12, fontWeight: 600, marginBottom: 4 }}>Events to send</legend>
        {groups.map((g) => <div key={g} style={{ display: 'flex', gap: 12, flexWrap: 'wrap', fontSize: 12 }}>
          <span style={{ minWidth: 150, opacity: 0.7 }}>{g}</span>
          {s.available_types.filter((t) => t.group === g).map((t) => <label key={t.id} style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
            <input type="checkbox" checked={draft.event_types.includes(t.id)}
              onChange={(e) => setDraft({ ...draft, event_types: e.target.checked ? [...draft.event_types, t.id] : draft.event_types.filter((x) => x !== t.id) })} />{t.label}</label>)}
        </div>)}
        <p className="ops-panel-note">At most one message per camera and event type every 5 minutes, and 10 per number per hour; extra alerts are summarised in one message.</p>
      </fieldset>
      {save.error && <p className="ops-inline-status ops-inline-error" role="alert">{errorText(save.error)}</p>}
      {save.isSuccess && !save.isPending && <p className="ops-inline-status" role="status">Saved.</p>}
      <div><button type="submit" className="ops-primary-button" disabled={save.isPending || invalid}>{save.isPending ? 'Saving…' : 'Save WhatsApp settings'}</button></div>
    </form>
    <div className="ops-info-card"><b>Recent WhatsApp alerts</b>
      {deliveries.error ? <p className="ops-error-text">{errorText(deliveries.error)}</p> : (deliveries.data?.length ?? 0) === 0 ? <p>Nothing sent yet.</p>
        : <div className="ops-table-wrap"><table className="ops-table"><thead><tr><th>Time</th><th>Event</th><th>To</th><th>How</th><th>Status</th><th>Error</th></tr></thead>
          <tbody>{deliveries.data!.map((d) => <tr key={`${d.event_id}-${d.phone}`}>
            <td><time>{new Date(d.updated_at).toLocaleString()}</time></td>
            <td>{d.event_id} · {s.available_types.find((t) => t.id === d.event_type)?.label ?? d.event_type}</td><td>{d.phone}</td>
            <td>{d.route ? ROUTE_LABEL[d.route] : '—'}</td>
            <td><span className={`ops-result ${STATUS_CLASS[d.status]}`}><i />{d.status}</span></td><td>{d.error ?? '—'}</td></tr>)}</tbody></table></div>}
    </div>
  </>
}
