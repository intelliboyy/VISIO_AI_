'use client'

// Settings → Notifications: SMTP server for department e-mails, a test mail and the recent deliveries (admin only).
import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError, useCan } from '@/lib/services/auth'
import { normalizeEmail } from '@/lib/services/emails'
import { DEFAULT_PORT, SECURITY_LABEL, notifyService, type NotifySettings, type NotifySettingsInput, type OutboxItem, type SmtpSecurity } from '@/lib/services/notify'

type Draft = NotifySettingsInput & { password: string | null }
const toDraft = (s: NotifySettings): Draft => ({ ...s, password: null })
const errorText = (e: unknown) => (e instanceof ApiError && Object.keys(e.fields).length ? Object.entries(e.fields).map(([k, v]) => `${k}: ${v}`).join(' · ') : e instanceof Error ? e.message : 'Failed')
const STATUS_CLASS: Record<OutboxItem['status'], string> = { sent: 'ops-result-success', pending: '', skipped: '', failed: 'ops-result-blocked' }
const FIELD: React.CSSProperties = { display: 'grid', gap: 4, fontSize: 11 }

export function NotificationsSettingsPanel() {
  const isAdmin = useCan('admin')
  if (!isAdmin) return <p className="ops-panel-note">Only administrators can change e-mail notifications.</p>
  return <Panel />
}

function Panel() {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['notify-settings'], queryFn: notifyService.get })
  const outbox = useQuery({ queryKey: ['notify-outbox'], queryFn: () => notifyService.outbox(20), refetchInterval: 15_000 })
  const [draft, setDraft] = useState<Draft | null>(null)
  const [to, setTo] = useState('')
  useEffect(() => { if (q.data && !draft) setDraft(toDraft(q.data)) }, [q.data, draft])
  const save = useMutation({ mutationFn: notifyService.save, onSuccess: (s) => { qc.setQueryData(['notify-settings'], s); setDraft(toDraft(s)) } })
  const test = useMutation({ mutationFn: notifyService.test, onSuccess: () => void qc.invalidateQueries({ queryKey: ['notify-outbox'] }) })
  if (q.error) return <p className="ops-error-text" role="alert">Could not load the notification settings: {errorText(q.error)}</p>
  if (!q.data || !draft) return <p className="ops-panel-note">Loading…</p>
  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => setDraft({ ...draft, [key]: value })
  const toValid = normalizeEmail(to) !== null
  return <>
    <form onSubmit={(e) => { e.preventDefault(); save.mutate(draft) }} style={{ display: 'grid', gap: 12 }}>
      <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}><input type="checkbox" checked={draft.enabled} onChange={(e) => set('enabled', e.target.checked)} />Send e-mail notifications to departments that have e-mail switched on</label>
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
        <label style={{ ...FIELD, flex: '2 1 220px' }}>SMTP server<input value={draft.host} onChange={(e) => set('host', e.target.value)} placeholder="smtp.example.com" autoComplete="off" /></label>
        <label style={{ ...FIELD, flex: '1 1 90px' }}>Port<input type="number" min={1} max={65535} value={draft.port} onChange={(e) => set('port', Number(e.target.value))} /></label>
        <label style={{ ...FIELD, flex: '1 1 200px' }}>Security
          <select value={draft.security} onChange={(e) => { const sec = e.target.value as SmtpSecurity; setDraft({ ...draft, security: sec, port: draft.port === DEFAULT_PORT[draft.security] ? DEFAULT_PORT[sec] : draft.port }) }}>
            {(Object.keys(SECURITY_LABEL) as SmtpSecurity[]).map((k) => <option key={k} value={k}>{SECURITY_LABEL[k]}</option>)}</select></label>
      </div>
      {draft.security === 'none' && <p className="ops-inline-status ops-inline-error" role="alert">Unencrypted: the user name, password and every message travel in clear text. Use only on a trusted network.</p>}
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
        <label style={{ ...FIELD, flex: '1 1 200px' }}>User name<input value={draft.username} onChange={(e) => set('username', e.target.value)} autoComplete="off" /></label>
        <label style={{ ...FIELD, flex: '1 1 200px' }}>Password
          <input type="password" value={draft.password ?? ''} onChange={(e) => set('password', e.target.value)} autoComplete="new-password"
            placeholder={q.data.password_set ? 'Saved — leave empty to keep' : ''} /></label>
        {q.data.password_set && <button type="button" className="ops-secondary-button" style={{ alignSelf: 'end' }} onClick={() => set('password', '')}>Clear saved password</button>}
      </div>
      <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
        <label style={{ ...FIELD, flex: '1 1 220px' }}>From address<input type="email" value={draft.from_address} onChange={(e) => set('from_address', e.target.value)} placeholder="vms@example.com" /></label>
        <label style={{ ...FIELD, flex: '1 1 180px' }}>From name<input value={draft.from_name} onChange={(e) => set('from_name', e.target.value)} placeholder="Visio-IT VMS" maxLength={100} /></label>
      </div>
      <label style={FIELD}>Address of this application (for links in the e-mails, optional)
        <input value={draft.public_url} onChange={(e) => set('public_url', e.target.value)} placeholder="https://vms.example.com" /></label>
      <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}><input type="checkbox" checked={draft.attach_snapshot} onChange={(e) => set('attach_snapshot', e.target.checked)} />Attach the event snapshot (files over 2 MB are skipped)</label>
      {save.error && <p className="ops-inline-status ops-inline-error" role="alert">{errorText(save.error)}</p>}
      {save.isSuccess && !save.isPending && <p className="ops-inline-status" role="status">Saved.</p>}
      <div><button type="submit" className="ops-primary-button" disabled={save.isPending}>{save.isPending ? 'Saving…' : 'Save notification settings'}</button></div>
    </form>
    <div className="ops-info-card"><b>Send test e-mail</b><p>Uses the saved settings. Save first if you changed something.</p>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        <input type="email" aria-label="Test recipient" value={to} onChange={(e) => setTo(e.target.value)} placeholder="ops@example.com" />
        <button type="button" className="ops-secondary-button" disabled={!toValid || test.isPending} onClick={() => test.mutate(to)}>{test.isPending ? 'Sending…' : 'Send test email'}</button></div>
      {test.data && (test.data.ok ? <p className="ops-inline-status" role="status">Test e-mail sent to {to}.</p> : <p className="ops-inline-status ops-inline-error" role="alert">Not sent: {test.data.error}</p>)}
      {test.error && <p className="ops-inline-status ops-inline-error" role="alert">{errorText(test.error)}</p>}
    </div>
    <div className="ops-info-card"><b>Recent deliveries</b>
      {outbox.error ? <p className="ops-error-text">{errorText(outbox.error)}</p> : (outbox.data?.length ?? 0) === 0 ? <p>Nothing queued yet.</p>
        : <div className="ops-table-wrap"><table className="ops-table"><thead><tr><th>Time</th><th>Subject</th><th>To</th><th>Status</th><th>Tries</th><th>Last error</th></tr></thead>
          <tbody>{outbox.data!.map((r) => <tr key={r.id}>
            <td><time>{r.created_at ? new Date(r.created_at).toLocaleString() : '—'}</time></td><td>{r.subject}</td><td>{r.recipients.join(', ')}</td>
            <td><span className={`ops-result ${STATUS_CLASS[r.status]}`}><i />{r.status}</span></td><td>{r.attempts}</td><td>{r.last_error ?? '—'}</td></tr>)}</tbody></table></div>}
    </div>
  </>
}
