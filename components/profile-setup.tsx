'use client'

// Account dialog (user menu): your name, the organization (administrators), change password, sign out.
// Without sign-in (development, VMS_AUTH=off) it is the old first-run profile: admin name + organization, once.
// Not shown in mock mode. First start with sign-in on is handled by the AuthGate (create the administrator).
import { useEffect, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Building2, KeyRound, LoaderCircle, LogOut, UserRound } from 'lucide-react'
import { USE_MOCK } from '@/lib/mock/cameras'
import { ApiError, authService, hasRole, ROLE_LABEL, useSession } from '@/lib/services/auth'
import { cleanName, PROFILE_KEY, profileService, useProfile, useProfileDialog } from '@/lib/services/profile'

export default function ProfileSetup() {
  const profile = useProfile()
  const { me, set: setSession } = useSession()
  const { open, setOpen } = useProfileDialog()
  const client = useQueryClient()
  const firstRun = !USE_MOCK && !me && profile.data?.configured === false
  const visible = firstRun || open
  const isAdmin = !me || hasRole(me, 'admin')
  const [name, setName] = useState('')
  const [org, setOrg] = useState('')
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [saving, setSaving] = useState(false)
  useEffect(() => {
    if (visible) {
      setName(me?.name ?? profile.data?.admin_name ?? ''); setOrg(profile.data?.organization ?? '')
      setCurrent(''); setNext(''); setError(''); setNotice('')
    }
  }, [visible, me, profile.data])
  if (!visible) return null
  const n = cleanName(name)
  const o = cleanName(org)
  const changingPassword = next.length > 0
  const save = async () => {
    if (!n.valid || (isAdmin && !o.valid)) { setError('Name and organization are required (up to 60 characters).'); return }
    if (changingPassword && (next.length < 8 || !current)) { setError('Enter your current password and a new one of at least 8 characters.'); return }
    setSaving(true); setError('')
    try {
      if (me) {
        const updated = await authService.updateMe({ name: n.value, ...(changingPassword ? { current_password: current, new_password: next } : {}) })
        setSession({ me: updated })
      }
      if (isAdmin && (o.value !== profile.data?.organization || (!me && n.value !== profile.data?.admin_name))) {
        client.setQueryData(PROFILE_KEY, await profileService.save(n.value, o.value))
      }
      if (changingPassword) { setNotice('Password changed. Other devices were signed out.'); setCurrent(''); setNext('') } else setOpen(false)
    } catch (e) {
      setError(e instanceof ApiError && Object.keys(e.fields).length ? Object.values(e.fields)[0] : e instanceof Error ? e.message : 'Could not save')
    } finally {
      setSaving(false)
    }
  }
  const signOut = async (everywhere: boolean) => {
    await authService.logout(everywhere).catch(() => undefined)
    setOpen(false)
    client.clear()
    setSession({ state: 'login', me: null })
  }
  return <div className="modal-backdrop profile-backdrop" onClick={() => !firstRun && setOpen(false)}>
    <form className="settings-modal profile-modal" role="dialog" aria-modal="true" aria-labelledby="profile-title"
      onClick={(e) => e.stopPropagation()} onSubmit={(e) => { e.preventDefault(); void save() }}>
      <div className="settings-head"><div><span className="eyebrow">{firstRun ? 'WELCOME' : me ? `${ROLE_LABEL[me.role].toUpperCase()} · ${me.username}` : 'PROFILE'}</span>
        <h2 id="profile-title">{firstRun ? 'Set up your control room' : me ? 'Your account' : 'Your name and organization'}</h2></div></div>
      <div className="profile-fields">
        {firstRun && <p>Two quick details: they appear in the header and the user menu for everyone using this system.</p>}
        <label><span><UserRound size={14} /> Your name</span>
          <input autoFocus value={name} maxLength={80} placeholder="e.g. Alex Morgan" onChange={(e) => setName(e.target.value)} aria-label="Your name" /></label>
        <label><span><Building2 size={14} /> Company / industry name</span>
          <input value={org} maxLength={80} placeholder="e.g. Acme Steel Works" onChange={(e) => setOrg(e.target.value)} aria-label="Company or industry name"
            disabled={!isAdmin} title={isAdmin ? undefined : 'Only an administrator can change this'} /></label>
        {me && <fieldset className="profile-password"><legend><KeyRound size={14} /> Change password <small>(optional)</small></legend>
          <input type="password" autoComplete="current-password" placeholder="Current password" value={current} onChange={(e) => setCurrent(e.target.value)} aria-label="Current password" />
          <input type="password" autoComplete="new-password" placeholder="New password (8+ characters)" value={next} onChange={(e) => setNext(e.target.value)} aria-label="New password" />
        </fieldset>}
        {notice && <small className="profile-notice" role="status">{notice}</small>}
        {error && <small className="profile-error" role="alert">{error}</small>}
      </div>
      <div className="settings-foot">
        {me ? <span className="profile-actions"><button type="button" className="button-secondary" onClick={() => void signOut(false)}><LogOut size={13} /> Sign out</button>
          <button type="button" className="text-button" onClick={() => void signOut(true)} title="End your sessions on every device">Sign out everywhere</button></span>
          : <span>Stored on this server</span>}
        <span className="profile-actions">
          {!firstRun && <button type="button" className="button-secondary" onClick={() => setOpen(false)}>Close</button>}
          <button type="submit" className="button-primary" disabled={saving || !n.valid || (isAdmin && !o.valid)}>{saving ? <LoaderCircle size={14} className="spin" /> : null}{firstRun ? 'Continue' : 'Save'}</button>
        </span></div>
    </form>
  </div>
}
