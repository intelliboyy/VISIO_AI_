'use client'

import { useEffect, useState } from 'react'

import { DisplayedCount, RealtimeIndicator, StatusbarConnection, StatusbarLatency } from '@/components/system/system-widgets'
import { useCameraStore } from '@/lib/stores/camera-store'
import { useSession } from '@/lib/services/auth'
import { APP_VERSION } from '@/lib/version'

function OnlineCount() {
  const label = useCameraStore((s) => `${s.cameras.filter((c) => c.status === 'online').length}/${s.cameras.length} cameras online`)
  return <span>{label}</span>
}

function TrialLeft() {
  const license = useSession((s) => s.license)
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => { const t = window.setInterval(() => setNow(Date.now()), 1000); return () => window.clearInterval(t) }, [])
  if (!license?.enabled || license.state !== 'active' || !license.expires_at) return null
  const s = Math.max(0, Math.floor(license.expires_at - now / 1000))
  const label = s >= 86400 ? `${Math.floor(s / 86400)} d ${Math.floor((s % 86400) / 3600)} h` : s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`
    : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
  return <span title="Demo trial: the software locks permanently when this reaches zero" style={{ color: s < 3600 ? 'var(--warning, #e0a030)' : undefined }}>Demo · {label} left</span>
}

export function StatusBar() {
  return <footer className="statusbar"><StatusbarConnection /><RealtimeIndicator /><OnlineCount /><DisplayedCount /><span className="status-spacer" /><TrialLeft /><StatusbarLatency /><span>v{APP_VERSION}</span></footer>
}
