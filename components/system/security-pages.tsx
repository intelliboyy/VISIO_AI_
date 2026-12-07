'use client'

// Users (create, role, department, enable/disable, reset password, delete), departments and the audit log — administrators only.
// Backend: app/api_auth.py. The last administrator cannot be removed, demoted or disabled (the server refuses).
import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowDownToLine, KeyRound, LoaderCircle, Pencil, Search, ShieldCheck, Trash2, UserPlus } from 'lucide-react'
import { ApiError, auditService, departmentsService, hasRole, ROLE_HELP, ROLE_LABEL, ROLES, SEVERITY_ORDER, useMe, usersService, type AuditEntry, type Department, type Me, type Role, type Severity } from '@/lib/services/auth'
import { groupEventTypes, toggleType } from '@/lib/notifications'
import { emailListError, parseEmailList } from '@/lib/services/emails'

const when = (ts: number | null) => (ts ? new Date(ts * 1000).toLocaleString() : 'Never')
const message = (e: unknown) => (e instanceof ApiError && Object.keys(e.fields).length ? Object.values(e.fields)[0] : e instanceof Error ? e.message : 'Failed')

function Header({ eyebrow, title, description, action }: { eyebrow: string; title: string; description: string; action?: React.ReactNode }) {
  return <div className="ops-page-header"><div><span className="ops-eyebrow">{eyebrow}</span><h1>{title}</h1><p>{description}</p></div>{action && <div className="ops-page-actions">{action}</div>}</div>
}

function AdminOnly({ children }: { children: React.ReactNode }) {
  const me = useMe()
  if (me && !hasRole(me, 'admin')) return <div className="ops-page"><div className="ops-empty"><ShieldCheck /><b>Administrators only</b><span>Ask an administrator for access.</span></div></div>
  return <>{children}</>
}

export function UsersAdminPage() {
  return <AdminOnly><UsersPanel /></AdminOnly>
}

function UsersPanel() {
  const qc = useQueryClient()
  const me = useMe()
  const users = useQuery({ queryKey: ['users'], queryFn: usersService.list })
  const departments = useQuery({ queryKey: ['departments'], queryFn: departmentsService.list })
  const deptList = departments.data?.items ?? []
  const [query, setQuery] = useState('')
  const [adding, setAdding] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const refresh = () => qc.invalidateQueries({ queryKey: ['users'] })
  const update = useMutation({
    mutationFn: ({ username, patch }: { username: string; patch: Parameters<typeof usersService.update>[1] }) => usersService.update(username, patch),
    onSuccess: (_, v) => { setError(''); setNotice(v.patch.password ? `New password set for ${v.username}. Their other sessions were signed out.` : `Saved ${v.username}.`); void refresh() },
    onError: (e) => { setNotice(''); setError(message(e)) },
  })
  const remove = useMutation({
    mutationFn: usersService.remove,
    onSuccess: (_, username) => { setError(''); setNotice(`Deleted ${username}.`); void refresh() },
    onError: (e) => { setNotice(''); setError(message(e)) },
  })
  const rows = useMemo(() => (users.data ?? []).filter((u) => `${u.username} ${u.name} ${u.role}`.toLowerCase().includes(query.toLowerCase())), [users.data, query])
  const resetPassword = (u: Me) => {
    const pw = window.prompt(`New password for ${u.username} (at least 8 characters):`)
    if (pw) update.mutate({ username: u.username, patch: { password: pw } })
  }
  return <div className="ops-page">
    <Header eyebrow="SYSTEM · ACCESS CONTROL" title="Users" description="Who can sign in and what they may do. Viewers watch; operators also run analyses and acknowledge events; administrators manage everything."
      action={<button className="ops-primary-button" type="button" onClick={() => setAdding(true)}><UserPlus aria-hidden="true" />Add user</button>} />
    {adding && <AddUser departments={deptList} onClose={() => setAdding(false)} onCreated={(u) => { setAdding(false); setError(''); setNotice(`Created ${u.username} (${ROLE_LABEL[u.role]}).`); void refresh() }} />}
    {notice && <p className="ops-inline-status" role="status">{notice}</p>}
    {error && <p className="ops-inline-status ops-inline-error" role="alert">{error}</p>}
    <section className="ops-panel">
      <div className="ops-toolbar"><label className="ops-search"><Search aria-hidden="true" /><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search users" aria-label="Search users" /></label></div>
      {users.isLoading ? <div className="ops-empty"><LoaderCircle className="spin" /></div>
        : users.error ? <div className="ops-empty"><b>Could not load users</b><span>{message(users.error)}</span></div>
        : <div className="ops-table-wrap"><table className="ops-table">
          <thead><tr><th>User</th><th>Role</th><th>Department</th><th>Status</th><th>Last sign-in</th><th><span className="sr-only">Actions</span></th></tr></thead>
          <tbody>{rows.map((u) => {
            const self = me?.username === u.username
            return <tr key={u.username}>
              <td><b>{u.name}{self && ' (you)'}</b><small>{u.username}</small></td>
              <td><select aria-label={`Role of ${u.username}`} value={u.role} disabled={update.isPending} onChange={(e) => update.mutate({ username: u.username, patch: { role: e.target.value as Role } })}>
                {ROLES.map((r) => <option key={r} value={r} title={ROLE_HELP[r]}>{ROLE_LABEL[r]}</option>)}</select></td>
              <td><select aria-label={`Department of ${u.username}`} value={u.department ?? ''} disabled={update.isPending} onChange={(e) => update.mutate({ username: u.username, patch: { department: e.target.value || null } })}>
                <option value="">No department</option>{deptList.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}</select></td>
              <td><button type="button" className={`ops-result ${u.enabled ? 'ops-result-success' : 'ops-result-blocked'} users-toggle`} disabled={update.isPending || self}
                title={self ? 'You cannot disable your own account' : u.enabled ? 'Disable (signs the user out)' : 'Enable'}
                onClick={() => update.mutate({ username: u.username, patch: { enabled: !u.enabled } })}><i />{u.enabled ? 'Active' : 'Disabled'}</button></td>
              <td>{when(u.last_login_at)}</td>
              <td><div className="ops-row-actions">
                <button type="button" aria-label={`Set a new password for ${u.username}`} title="Set a new password" onClick={() => resetPassword(u)}><KeyRound /></button>
                <button type="button" aria-label={`Delete ${u.username}`} title={self ? 'You cannot delete your own account' : 'Delete'} disabled={self || remove.isPending}
                  onClick={() => { if (window.confirm(`Delete ${u.username}? They will no longer be able to sign in.`)) remove.mutate(u.username) }}><Trash2 /></button>
              </div></td>
            </tr>
          })}</tbody>
        </table></div>}
      <div className="ops-panel-footer"><span>{rows.length} of {users.data?.length ?? 0} users</span><span>Administrators see every event; other users only the events of their department. Changes are recorded in the audit log</span></div>
    </section>
  </div>
}

function AddUser({ departments, onClose, onCreated }: { departments: Department[]; onClose: () => void; onCreated: (u: Me) => void }) {
  const [form, setForm] = useState({ username: '', name: '', role: 'viewer' as Role, password: '', department: '' })
  const [error, setError] = useState('')
  const create = useMutation({ mutationFn: usersService.create, onSuccess: onCreated, onError: (e) => setError(message(e)) })
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => setForm({ ...form, [k]: e.target.value })
  return <form className="ops-panel users-add" onSubmit={(e) => { e.preventDefault(); create.mutate({ ...form, department: form.department || null }) }}>
    <div className="ops-panel-heading"><div><h2>Add user</h2><p>Share the password with the person; they can change it in their account menu.</p></div></div>
    <div className="users-add-fields">
      <label>Username<input required value={form.username} onChange={set('username')} autoComplete="off" maxLength={32} /></label>
      <label>Name<input value={form.name} onChange={set('name')} maxLength={60} /></label>
      <label>Role<select value={form.role} onChange={set('role')}>{ROLES.map((r) => <option key={r} value={r}>{ROLE_LABEL[r]} — {ROLE_HELP[r]}</option>)}</select></label>
      <label>Department<select value={form.department} onChange={set('department')}><option value="">No department</option>{departments.map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}</select></label>
      <label>Password<input required type="password" value={form.password} onChange={set('password')} autoComplete="new-password" minLength={8} /></label>
    </div>
    {error && <p className="ops-inline-status ops-inline-error" role="alert">{error}</p>}
    <div className="ops-panel-footer"><span /><span className="ops-page-actions"><button type="button" className="ops-secondary-button" onClick={onClose}>Cancel</button>
      <button type="submit" className="ops-primary-button" disabled={create.isPending || !form.username || form.password.length < 8}>Create user</button></span></div>
  </form>
}

const TYPES_STYLE: React.CSSProperties = { display: 'flex', flexWrap: 'wrap', gap: 10 }
const GROUP_STYLE: React.CSSProperties = { border: '1px solid var(--border)', borderRadius: 6, padding: '4px 10px 8px', display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11, minWidth: 170 }

export function DepartmentsAdminPage() {
  return <AdminOnly><DepartmentsPanel /></AdminOnly>
}

function DepartmentsPanel() {
  const qc = useQueryClient()
  const data = useQuery({ queryKey: ['departments'], queryFn: departmentsService.list })
  const [adding, setAdding] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const refresh = () => { void qc.invalidateQueries({ queryKey: ['departments'] }); void qc.invalidateQueries({ queryKey: ['users'] }) }
  const fail = (e: unknown) => { setNotice(''); setError(message(e)) }
  const update = useMutation({
    mutationFn: ({ id, patch }: { id: string; patch: Parameters<typeof departmentsService.update>[1] }) => departmentsService.update(id, patch),
    onSuccess: (d) => { setError(''); setNotice(`Saved ${d.name}.`); refresh() }, onError: fail,
  })
  const remove = useMutation({
    mutationFn: (d: Department) => departmentsService.remove(d.id),
    onSuccess: (_, d) => { setError(''); setNotice(`Deleted ${d.name}.`); refresh() },
    onError: (e) => { setNotice(''); setError(e instanceof ApiError && e.code === 'DEPARTMENT_IN_USE' ? 'Move or unassign the users of this department first (Users page).' : message(e)) },
  })
  const types = data.data?.event_types ?? []
  const groups = useMemo(() => groupEventTypes(types), [types])
  const rename = (d: Department) => {
    const name = window.prompt('New name for this department:', d.name)
    if (name && name.trim() && name.trim() !== d.name) update.mutate({ id: d.id, patch: { name: name.trim() } })
  }
  return <div className="ops-page">
    <Header eyebrow="SYSTEM · ACCESS CONTROL" title="Departments" description="Decide which events each department receives. Users see only the events of their department; administrators see everything. The server enforces this."
      action={<button className="ops-primary-button" type="button" onClick={() => setAdding(true)}><UserPlus aria-hidden="true" />Add department</button>} />
    {adding && <AddDepartment groups={groups} onClose={() => setAdding(false)} onCreated={(d) => { setAdding(false); setError(''); setNotice(`Created ${d.name}.`); refresh() }} />}
    {notice && <p className="ops-inline-status" role="status">{notice}</p>}
    {error && <p className="ops-inline-status ops-inline-error" role="alert">{error}</p>}
    <section className="ops-panel">
      {data.isLoading ? <div className="ops-empty"><LoaderCircle className="spin" /></div>
        : data.error ? <div className="ops-empty"><b>Could not load departments</b><span>{message(data.error)}</span></div>
        : (data.data?.items.length ?? 0) === 0 ? <div className="ops-empty"><b>No departments</b><span>Without a department, non-administrators receive no events.</span></div>
        : <div className="ops-table-wrap"><table className="ops-table">
          <thead><tr><th>Department</th><th>Minimum severity</th><th>Event types</th><th>E-mail</th><th><span className="sr-only">Actions</span></th></tr></thead>
          <tbody>{data.data!.items.map((d) => <tr key={d.id}>
            <td><b>{d.name}</b><small>{d.id}</small></td>
            <td><select aria-label={`Minimum severity of ${d.name}`} value={d.severity_floor ?? ''} disabled={update.isPending}
              onChange={(e) => update.mutate({ id: d.id, patch: { severity_floor: (e.target.value || null) as Severity | null } })}>
              <option value="">Every severity</option>{SEVERITY_ORDER.map((s) => <option key={s} value={s}>{s[0].toUpperCase() + s.slice(1)} and above</option>)}</select></td>
            <td><div style={TYPES_STYLE}>{groups.map((g) => <fieldset key={g.group} style={GROUP_STYLE}><legend>{g.group}</legend>
              {g.items.map((t) => <label key={t.id}><input type="checkbox" checked={d.event_types.includes(t.id)} disabled={update.isPending}
                onChange={() => update.mutate({ id: d.id, patch: { event_types: toggleType(d.event_types, t.id) } })} />{t.label}</label>)}</fieldset>)}</div></td>
            <td><EmailCell dept={d} busy={update.isPending} onChange={(patch) => update.mutate({ id: d.id, patch })} /></td>
            <td><div className="ops-row-actions">
              <button type="button" aria-label={`Rename ${d.name}`} title="Rename" onClick={() => rename(d)}><Pencil /></button>
              <button type="button" aria-label={`Delete ${d.name}`} title="Delete" disabled={remove.isPending}
                onClick={() => { if (window.confirm(`Delete ${d.name}? Departments that still have users cannot be deleted.`)) remove.mutate(d) }}><Trash2 /></button>
            </div></td>
          </tr>)}</tbody>
        </table></div>}
      <div className="ops-panel-footer"><span>{data.data?.items.length ?? 0} departments</span><span>Users without a department receive no events · changes are recorded in the audit log</span></div>
    </section>
  </div>
}

function EmailCell({ dept, busy, onChange }: { dept: Department; busy: boolean; onChange: (patch: { emails?: string[]; email_enabled?: boolean }) => void }) {
  const saved = dept.emails.join(', ')
  const [text, setText] = useState(saved)
  useEffect(() => setText(saved), [saved])
  const error = emailListError(text)
  const dirty = !error && parseEmailList(text).emails.join(', ') !== saved
  return <div style={{ display: 'grid', gap: 6, minWidth: 220, fontSize: 11 }}>
    <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}><input type="checkbox" checked={dept.email_enabled} disabled={busy}
      onChange={(e) => onChange({ email_enabled: e.target.checked })} />Email this department</label>
    <textarea aria-label={`E-mail addresses of ${dept.name}`} rows={2} value={text} placeholder="ops@example.com, lead@example.com" aria-invalid={!!error}
      onChange={(e) => setText(e.target.value)} />
    {error && <span className="ops-inline-error" role="alert">{error}</span>}
    {dirty && <button type="button" className="ops-secondary-button" disabled={busy} onClick={() => onChange({ emails: parseEmailList(text).emails })}>Save addresses</button>}
  </div>
}

function AddDepartment({ groups, onClose, onCreated }: { groups: ReturnType<typeof groupEventTypes>; onClose: () => void; onCreated: (d: Department) => void }) {
  const [name, setName] = useState('')
  const [selected, setSelected] = useState<string[]>([])
  const [floor, setFloor] = useState<Severity | ''>('')
  const [emails, setEmails] = useState('')
  const [emailEnabled, setEmailEnabled] = useState(false)
  const [error, setError] = useState('')
  const emailError = emailListError(emails)
  const create = useMutation({ mutationFn: departmentsService.create, onSuccess: onCreated, onError: (e) => setError(message(e)) })
  return <form className="ops-panel users-add" onSubmit={(e) => { e.preventDefault(); create.mutate({ name, event_types: selected, severity_floor: floor || null, emails: parseEmailList(emails).emails, email_enabled: emailEnabled }) }}>
    <div className="ops-panel-heading"><div><h2>Add department</h2><p>Pick the event types it receives and, optionally, the lowest severity.</p></div></div>
    <div className="users-add-fields">
      <label>Name<input required value={name} onChange={(e) => setName(e.target.value)} maxLength={40} /></label>
      <label>Minimum severity<select value={floor} onChange={(e) => setFloor(e.target.value as Severity | '')}><option value="">Every severity</option>{SEVERITY_ORDER.map((s) => <option key={s} value={s}>{s[0].toUpperCase() + s.slice(1)} and above</option>)}</select></label>
    </div>
    <div style={TYPES_STYLE}>{groups.map((g) => <fieldset key={g.group} style={GROUP_STYLE}><legend>{g.group}</legend>
      {g.items.map((t) => <label key={t.id}><input type="checkbox" checked={selected.includes(t.id)} onChange={() => setSelected(toggleType(selected, t.id))} />{t.label}</label>)}</fieldset>)}</div>
    <div className="users-add-fields">
      <label>E-mail addresses<input value={emails} onChange={(e) => setEmails(e.target.value)} placeholder="ops@example.com, lead@example.com" aria-invalid={!!emailError} /></label>
      <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}><input type="checkbox" checked={emailEnabled} onChange={(e) => setEmailEnabled(e.target.checked)} />Email this department</label>
    </div>
    {emailError && <p className="ops-inline-status ops-inline-error" role="alert">{emailError}</p>}
    {error && <p className="ops-inline-status ops-inline-error" role="alert">{error}</p>}
    <div className="ops-panel-footer"><span /><span className="ops-page-actions"><button type="button" className="ops-secondary-button" onClick={onClose}>Cancel</button>
      <button type="submit" className="ops-primary-button" disabled={create.isPending || !name.trim() || !!emailError}>Create department</button></span></div>
  </form>
}

const OUTCOME_FILTERS = ['All results', 'ok', 'failed', 'blocked'] as const

export function AuditLogPage() {
  return <AdminOnly><AuditPanel /></AdminOnly>
}

function AuditPanel() {
  const [query, setQuery] = useState('')
  const [outcome, setOutcome] = useState<(typeof OUTCOME_FILTERS)[number]>('All results')
  const audit = useQuery({ queryKey: ['audit'], queryFn: () => auditService.list({ limit: 1000 }), refetchInterval: 15_000 })
  const rows = useMemo(() => (audit.data ?? []).filter((r: AuditEntry) =>
    (outcome === 'All results' || r.outcome.startsWith(outcome)) && `${r.actor} ${r.action} ${r.target ?? ''} ${r.ip ?? ''}`.toLowerCase().includes(query.toLowerCase())), [audit.data, query, outcome])
  const today = (audit.data ?? []).filter((r) => new Date(r.ts * 1000).toDateString() === new Date().toDateString())
  return <div className="ops-page">
    <Header eyebrow="SYSTEM · SECURITY" title="Audit log" description="Sign-ins, user and camera changes, analysis sessions, settings and event acknowledgements — who, what, when, from where."
      action={<a className="ops-secondary-button" href={auditService.csvUrl()} download><ArrowDownToLine aria-hidden="true" />Export CSV</a>} />
    <div className="ops-summary-grid">
      <div className="ops-summary-card"><span className="ops-summary-icon"><ShieldCheck /></span><small>Entries today</small><b>{today.length}</b><span>Across all users</span></div>
      <div className="ops-summary-card"><span className="ops-summary-icon"><ShieldCheck /></span><small>Failed or blocked today</small><b>{today.filter((r) => r.outcome !== 'ok').length}</b><span>Wrong passwords, refused changes</span></div>
      <div className="ops-summary-card"><span className="ops-summary-icon"><ShieldCheck /></span><small>Last activity</small><b>{audit.data?.[0] ? new Date(audit.data[0].ts * 1000).toLocaleTimeString() : '—'}</b><span>{audit.data?.[0]?.actor ?? 'No entries yet'}</span></div>
    </div>
    <section className="ops-panel">
      <div className="ops-toolbar"><label className="ops-search"><Search aria-hidden="true" /><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search actor, action, target or address" aria-label="Search audit log" /></label>
        <label className="ops-select-wrap"><select value={outcome} onChange={(e) => setOutcome(e.target.value as (typeof OUTCOME_FILTERS)[number])} aria-label="Result">{OUTCOME_FILTERS.map((o) => <option key={o}>{o}</option>)}</select></label></div>
      {audit.isLoading ? <div className="ops-empty"><LoaderCircle className="spin" /></div>
        : audit.error ? <div className="ops-empty"><b>Could not load the audit log</b><span>{message(audit.error)}</span></div>
        : rows.length === 0 ? <div className="ops-empty"><b>No entries</b></div>
        : <div className="ops-table-wrap"><table className="ops-table">
          <thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>Result</th><th>Address</th></tr></thead>
          <tbody>{rows.map((r, i) => <tr key={`${r.ts}-${i}`}>
            <td><time>{new Date(r.ts * 1000).toLocaleString()}</time></td>
            <td><b>{r.actor}</b>{r.role && <small>{ROLE_LABEL[r.role] ?? r.role}</small>}</td>
            <td><code>{r.action}</code></td><td>{r.target ?? '—'}</td>
            <td><span className={`ops-result ${r.outcome === 'ok' ? 'ops-result-success' : 'ops-result-blocked'}`}><i />{r.outcome}</span></td>
            <td>{r.ip ?? '—'}</td>
          </tr>)}</tbody>
        </table></div>}
      <div className="ops-panel-footer"><span>Showing {rows.length} of {audit.data?.length ?? 0} entries (newest first)</span><span>Read-only · kept in the data folder (audit.log)</span></div>
    </section>
  </div>
}
