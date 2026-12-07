'use client'

// Settings → Remote access: "Connect a phone" shows a QR code for the phone app; everything else is automatic.
// A site's own Cloudflare tunnel (stable address) is optional, under Advanced. Admin only.
import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError, useCan } from '@/lib/services/auth'
import { normalizeTunnelUrl, remoteService, type RemoteAccessSettings } from '@/lib/services/remote'

const FIELD: React.CSSProperties = { display: 'grid', gap: 4, fontSize: 11 }
const INPUT: React.CSSProperties = { border: '1px solid rgba(127,127,127,.35)', borderRadius: 6, padding: '8px 10px', background: 'transparent' }
const errorText = (e: unknown) => (e instanceof ApiError && Object.keys(e.fields).length ? Object.values(e.fields).join(' · ') : e instanceof Error ? e.message : 'Failed')
const STATE_TEXT: Record<RemoteAccessSettings['state'], string> = {
  off: 'Off: this app can be opened only on this computer.',
  connecting: 'Setting up the connection…',
  connected: 'On: paired phones can connect from anywhere.',
  error: 'Not working',
}

export function RemoteAccessSettingsPanel() {
  const isAdmin = useCan('admin')
  if (!isAdmin) return <p className="ops-panel-note">Only administrators can change remote access.</p>
  return <Panel />
}

function Panel() {
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['remote-access'], queryFn: remoteService.get, refetchInterval: 5_000 })
  const [showCode, setShowCode] = useState(false)
  const connect = useMutation({ mutationFn: remoteService.connectPhone, onSuccess: () => { setShowCode(true); void qc.invalidateQueries({ queryKey: ['remote-access'] }) } })
  // while the code is open, ask again until it is ready, then keep it current (the address changes after a restart)
  const pairing = useQuery({ queryKey: ['phone-pairing'], queryFn: remoteService.pairing, enabled: showCode, refetchInterval: (query) => (query.state.data?.ready ? 10_000 : 2_000) })
  const save = useMutation({ mutationFn: remoteService.save, onSuccess: (s) => { qc.setQueryData(['remote-access'], s); void qc.invalidateQueries({ queryKey: ['phone-pairing'] }) } })
  if (q.error && !q.data) return <p className="ops-error-text" role="alert">Could not load the remote access settings: {errorText(q.error)}</p>
  if (!q.data) return <p className="ops-panel-note">Loading…</p>
  const s = q.data
  const code = pairing.data
  return <>
    <div className="ops-info-card" style={{ display: 'grid', gap: 10 }}>
      <b>Phone app</b>
      <p role="status" className={s.state === 'error' ? 'ops-error-text' : undefined}>{STATE_TEXT[s.state]}{s.problem ? `: ${s.problem}` : ''}</p>
      {!showCode && <div><button type="button" className="ops-primary-button" disabled={connect.isPending} onClick={() => connect.mutate()}>{connect.isPending ? 'Starting…' : 'Connect a phone'}</button></div>}
      {connect.error && <p className="ops-inline-status ops-inline-error" role="alert">{errorText(connect.error)}</p>}
      {showCode && (code?.ready && code.qr
        ? <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'center' }}>
            {/* eslint-disable-next-line @next/next/no-img-element -- a data: URL made by this PC */}
            <img src={code.qr} alt="QR code for the phone app" width={220} height={220} style={{ background: '#fff', borderRadius: 8, imageRendering: 'pixelated' }} />
            <ol style={{ margin: 0, paddingLeft: 18, fontSize: 12, display: 'grid', gap: 6 }}>
              <li>Open the Visio-IT phone app and tap <b>Scan QR code</b>.</li>
              <li>Scan this code.</li>
              <li>Sign in with your username and password.</li>
              <li>Show this code only to people who should have the app.</li>
            </ol>
          </div>
        : <p role="status">{code?.state === 'error' ? `Not working: ${code.problem}` : 'Preparing the code… this can take half a minute.'}</p>)}
      {showCode && <div><button type="button" className="ops-secondary-button" onClick={() => setShowCode(false)}>Hide code</button></div>}
      {s.enabled && <div><button type="button" className="ops-secondary-button" disabled={save.isPending} onClick={() => { setShowCode(false); save.mutate({ enabled: false }) }}>Turn remote access off</button></div>}
      <p className="ops-panel-note">Cameras are not exposed: they connect only to this computer. Camera status and events travel through Cloudflare, and anyone who has the address can try to sign in, so use strong passwords. This computer must be on, with internet.</p>
    </div>
    <Advanced s={s} busy={save.isPending} error={save.error} saved={save.isSuccess} onSave={save.mutate} />
  </>
}

function Advanced({ s, busy, error, saved, onSave }: { s: RemoteAccessSettings; busy: boolean; error: unknown; saved: boolean; onSave: (input: Parameters<typeof remoteService.save>[0]) => void }) {
  const [token, setToken] = useState('')
  const [address, setAddress] = useState(s.public_url)
  useEffect(() => { setAddress(s.public_url); setToken('') }, [s.public_url, s.mode])
  const url = normalizeTunnelUrl(address)
  const incomplete = !url || (!s.token_set && token.trim() === '')
  return <details className="ops-info-card">
    <summary style={{ cursor: 'pointer', fontWeight: 600, fontSize: 12 }}>Advanced: use your own Cloudflare address ({s.mode === 'token' ? 'in use' : 'optional'})</summary>
    <div style={{ display: 'grid', gap: 10, marginTop: 10 }}>
      <p>Without this the app uses a free temporary Cloudflare address (no uptime guarantee). For a permanent address, create a tunnel in the Cloudflare dashboard with a public hostname for the service <b>{s.local_service}</b>.</p>
      <form onSubmit={(e) => { e.preventDefault(); if (!incomplete && url) onSave({ enabled: true, mode: 'token', public_url: url, ...(token.trim() ? { token: token.trim() } : {}) }) }} style={{ display: 'grid', gap: 10 }}>
        <label style={FIELD}>Tunnel token
          <input style={INPUT} type="password" value={token} autoComplete="new-password" spellCheck={false} placeholder={s.token_set ? 'Saved — leave empty to keep' : 'Paste the token or the install command'} onChange={(e) => setToken(e.target.value)} /></label>
        <label style={FIELD}>Public address
          <input style={INPUT} value={address} autoComplete="off" spellCheck={false} placeholder="https://client1.example.com" aria-invalid={url === null} onChange={(e) => setAddress(e.target.value)} /></label>
        {url === null && <p className="ops-inline-status ops-inline-error">Enter the address like https://client1.example.com</p>}
        {error ? <p className="ops-inline-status ops-inline-error" role="alert">{errorText(error)}</p> : null}
        {saved && !busy && <p className="ops-inline-status" role="status">Saved.</p>}
        <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
          <button type="submit" className="ops-primary-button" disabled={busy || incomplete}>{busy ? 'Saving…' : 'Use this address'}</button>
          {s.token_set && <button type="button" className="ops-secondary-button" disabled={busy} onClick={() => onSave({ enabled: s.enabled, token: '' })}>Back to automatic</button>}
        </div>
      </form>
    </div>
  </details>
}
