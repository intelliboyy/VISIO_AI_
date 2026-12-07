'use client'

// Sign-in gate: nothing behind it (camera sync, realtime, pages) runs until the session is known.
// First start → "create the administrator" (only on the computer running Visio-IT VMS); later → sign in.
// The session refreshes itself in the background; a request that still gets 401 brings the sign-in screen back.
import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { BrandLogo } from '@/components/brand-logo'
import { useQueryClient } from '@tanstack/react-query'
import { Building2, KeyRound, LoaderCircle, LockKeyhole, ShieldOff, UserRound } from 'lucide-react'
import { USE_MOCK } from '@/lib/mock/cameras'
import { ApiError, AUTH_REQUIRED_EVENT, LICENSE_LOCKED_EVENT, authService, gateFor, licenseService, refreshSession, useSession } from '@/lib/services/auth'
import { cleanName, PROFILE_KEY } from '@/lib/services/profile'

const REFRESH_EVERY_MS = 10 * 60 * 1000          // access token lives 15 min

export default function AuthGate({ children }: { children: ReactNode }) {
  const { state, set, license } = useSession()
  const client = useQueryClient()

  const check = useCallback(async () => {
    try {
      let status = await authService.status()
      if (status.auth_enabled && !status.setup_required && !status.user && (await refreshSession())) status = await authService.status()
      set({ ...gateFor(status), setupAllowedHere: status.setup_allowed_here, license: status.license ?? null })
    } catch {
      set({ state: 'offline' })
    }
  }, [set])

  useEffect(() => {
    if (USE_MOCK) { set({ state: 'ready', me: null }); return }
    void check()
    const onRequired = () => { set({ state: 'login', me: null }); client.clear() }
    window.addEventListener(AUTH_REQUIRED_EVENT, onRequired)
    return () => window.removeEventListener(AUTH_REQUIRED_EVENT, onRequired)
  }, [check, client, set])

  useEffect(() => {                                   // keep the session alive while the app is open
    if (USE_MOCK || state !== 'ready') return
    const t = window.setInterval(() => { void refreshSession() }, REFRESH_EVERY_MS)
    return () => window.clearInterval(t)
  }, [state])

  useEffect(() => {                                   // Demo edition: notice the end of the trial while the app is open
    if (USE_MOCK || !license?.enabled || state === 'locked') return
    const t = window.setInterval(() => {
      void licenseService.status().then((l) => {
        if (l.state === 'locked') { set({ state: 'locked', me: null, license: l }); client.clear() }
        else set({ license: l })
      }).catch(() => undefined)
    }, 5000)
    const onLocked = () => { set({ state: 'locked', me: null }); client.clear() }
    window.addEventListener(LICENSE_LOCKED_EVENT, onLocked)
    return () => { window.clearInterval(t); window.removeEventListener(LICENSE_LOCKED_EVENT, onLocked) }
  }, [license?.enabled, state, client, set])

  if (state === 'ready') return <>{children}</>
  if (state === 'locked') return <LockedCard />
  if (state === 'activate') return <ActivateForm onDone={() => void check()} />
  if (state === 'loading') return <div className="auth-backdrop" aria-busy="true"><div className="auth-loading"><BrandLogo size={64} /><LoaderCircle className="spin" aria-label="Loading" /></div></div>
  if (state === 'offline') return <AuthCard title="Cannot reach the Visio-IT VMS service" eyebrow="OFFLINE">
    <p className="auth-text">The local service is not answering. It restarts by itself; if this stays, close and reopen the app.</p>
    <div className="settings-foot"><span /><button type="button" className="button-primary" onClick={() => void check()}>Try again</button></div>
  </AuthCard>
  if (state === 'setup') return <SetupForm onDone={() => { void client.invalidateQueries({ queryKey: PROFILE_KEY }); void check() }} />
  return <LoginForm onDone={() => void check()} />
}

function AuthCard({ eyebrow, title, children, onSubmit }: { eyebrow: string; title: string; children: ReactNode; onSubmit?: () => void }) {
  return <div className="auth-backdrop">
    <form className="settings-modal profile-modal auth-card" aria-labelledby="auth-title" onSubmit={(e) => { e.preventDefault(); onSubmit?.() }}>
      <div className="settings-head"><div><BrandLogo size={44} className="auth-logo" /><span className="eyebrow">{eyebrow}</span><h2 id="auth-title">{title}</h2></div></div>
      {children}
    </form>
  </div>
}

function Field({ icon, label, error, ...input }: { icon: ReactNode; label: string; error?: string } & React.InputHTMLAttributes<HTMLInputElement>) {
  return <label><span>{icon} {label}</span><input aria-label={label} aria-invalid={!!error} {...input} />{error && <small className="profile-error">{error}</small>}</label>
}

function LockedCard() {
  return <AuthCard eyebrow="TRIAL ENDED" title="This copy is locked">
    <div className="auth-text">
      <p style={{ display: 'flex', gap: 10, alignItems: 'center', margin: 0 }}><ShieldOff size={18} aria-hidden /> The trial period of this Demo version has ended.</p>
      <p>The software is permanently locked on this computer and cannot be used again, including after a reinstall. To continue, contact Visio-IT for a licensed version.</p>
    </div>
  </AuthCard>
}

function ActivateForm({ onDone }: { onDone: () => void }) {
  const [key, setKey] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async () => {
    setBusy(true); setError('')
    try {
      await licenseService.activate(key)
      onDone()
    } catch (e) {
      setError(e instanceof ApiError && e.code === 'RATE_LIMITED' ? 'Too many attempts. Wait a few minutes and try again.' : e instanceof Error ? e.message : 'Activation failed')
    } finally {
      setBusy(false)
    }
  }
  return <AuthCard eyebrow="DEMO VERSION" title="Enter your licence key" onSubmit={() => void submit()}>
    <div className="profile-fields">
      <p>This is a time-limited demo. Paste the licence key you received from Visio-IT. The trial starts when you activate it and cannot be paused or restarted.</p>
      <label><span><KeyRound size={14} /> Licence key</span>
        <textarea aria-label="Licence key" aria-invalid={!!error} autoFocus rows={4} spellCheck={false} value={key} onChange={(e) => setKey(e.target.value)}
          style={{ width: '100%', fontFamily: 'monospace', fontSize: 11, resize: 'vertical' }} /></label>
      {error && <small className="profile-error" role="alert">{error}</small>}
    </div>
    <div className="settings-foot"><span>Works offline. Stored on this computer.</span>
      <button type="submit" className="button-primary" disabled={busy || key.trim().length < 20}>{busy ? <LoaderCircle size={14} className="spin" /> : null}Activate</button></div>
  </AuthCard>
}

function LoginForm({ onDone }: { onDone: () => void }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async () => {
    setBusy(true); setError('')
    try {
      await authService.login(username.trim(), password)
      onDone()
    } catch (e) {
      setError(e instanceof ApiError && e.code === 'RATE_LIMITED' ? 'Too many attempts. Wait a few minutes and try again.'
        : e instanceof Error ? e.message : 'Sign-in failed')
      setPassword('')
    } finally {
      setBusy(false)
    }
  }
  return <AuthCard eyebrow="VISIO-IT VMS" title="Sign in" onSubmit={() => void submit()}>
    <div className="profile-fields">
      <Field icon={<UserRound size={14} />} label="Username" autoFocus autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} />
      <Field icon={<KeyRound size={14} />} label="Password" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
      {error && <small className="profile-error" role="alert">{error}</small>}
    </div>
    <div className="settings-foot"><span>Forgot it? An administrator can set a new password under Users.</span>
      <button type="submit" className="button-primary" disabled={busy || !username.trim() || !password}>{busy ? <LoaderCircle size={14} className="spin" /> : null}Sign in</button></div>
  </AuthCard>
}

function SetupForm({ onDone }: { onDone: () => void }) {
  const allowed = useSession((s) => s.setupAllowedHere)
  const [name, setName] = useState('')
  const [org, setOrg] = useState('')
  const [username, setUsername] = useState('admin')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  if (!allowed) return <AuthCard eyebrow="FIRST START" title="Finish setup on the Visio-IT VMS computer">
    <p className="auth-text">The administrator account is created on the computer that runs Visio-IT VMS (for safety it cannot be done from another device). Open the app there, create the account, then sign in here.</p>
  </AuthCard>
  const n = cleanName(name)
  const o = cleanName(org)
  const local = {
    ...(password && password.length < 8 ? { password: 'At least 8 characters' } : {}),
    ...(confirm && confirm !== password ? { confirm: 'Does not match' } : {}),
  }
  // Say what is still needed: a disabled button alone leaves people clicking it.
  const missing = [
    !n.valid && 'your name (up to 60 characters)',
    !o.valid && 'company name (up to 60 characters)',
    username.trim().length < 2 && 'a username (2 or more characters)',
    password.length < 8 && 'a password (8 or more characters)',
    password.length >= 8 && confirm !== password && 'the same password again',
  ].filter(Boolean)
  const ok = missing.length === 0
  const submit = async () => {
    if (!ok) return
    setBusy(true); setErrors({})
    try {
      await authService.setup({ username: username.trim(), password, name: n.value, organization: o.value })
      onDone()
    } catch (e) {
      setErrors(e instanceof ApiError ? { ...e.fields, form: Object.keys(e.fields).length ? '' : e.message } : { form: 'Setup failed' })
    } finally {
      setBusy(false)
    }
  }
  return <AuthCard eyebrow="WELCOME" title="Set up your control room" onSubmit={() => void submit()}>
    <div className="profile-fields">
      <p>Create the administrator account. You will stay signed in on this computer; other people get their own accounts under Users.</p>
      <Field icon={<UserRound size={14} />} label="Your name" autoFocus value={name} maxLength={80} placeholder="e.g. Alex Morgan" onChange={(e) => setName(e.target.value)} />
      <Field icon={<Building2 size={14} />} label="Company / industry name" value={org} maxLength={80} placeholder="e.g. Acme Steel Works" onChange={(e) => setOrg(e.target.value)} error={errors.organization} />
      <Field icon={<UserRound size={14} />} label="Username" autoComplete="username" value={username} maxLength={32} onChange={(e) => setUsername(e.target.value)} error={errors.username} />
      <Field icon={<LockKeyhole size={14} />} label="Password" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} error={local.password ?? errors.password} />
      <Field icon={<LockKeyhole size={14} />} label="Repeat password" type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} error={local.confirm} />
      {errors.form && <small className="profile-error" role="alert">{errors.form}</small>}
    </div>
    <div className="settings-foot"><span id="setup-needs" aria-live="polite">{ok ? 'Stored on this computer only' : `Still needed: ${missing.join(', ')}.`}</span>
      <button type="submit" className="button-primary" aria-describedby="setup-needs" disabled={busy || !ok}>{busy ? <LoaderCircle size={14} className="spin" /> : null}Create account</button></div>
  </AuthCard>
}
