'use client'

import { EvidenceSettingsPanel } from '@/components/system/evidence-settings'
import { NotificationsSettingsPanel } from '@/components/system/notifications-settings'
import { WhatsAppSettingsPanel } from '@/components/system/whatsapp-settings'
import { RemoteAccessSettingsPanel } from '@/components/system/remote-access-settings'
import { BrandLogo } from '@/components/brand-logo'
import { USE_MOCK } from '@/lib/mock/cameras'
import { AdminName, RoleLabel } from '@/components/profile-badges'
import { useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { SiteTimezone } from '@/components/system/site-timezone'
import { useDialog } from '@/components/ui/use-dismiss'
import { analyticsService } from '@/lib/services/analytics'
import { ACCENTS, parsePreferences, serializePreferences, SNAPSHOT_REFRESH, TIMEZONES, usePreferences, type Preferences } from '@/lib/stores/preferences-store'
import { useWallStore } from '@/lib/stores/wall-store'
import { APP_VERSION } from '@/lib/version'
import { Check, Download, Settings2, Upload, X } from 'lucide-react'
import { ConnectionStatus, GpuPicker } from '@/components/system/system-widgets'

const sections = ['Appearance', 'Alerts & sound', 'Analytics defaults', 'Time & region', 'Data & retention', 'Notifications', 'WhatsApp', 'Remote access', 'Hardware', 'Connection', 'Account', 'Export / import', 'About']
const DEMO_ALGORITHMS = [['restricted_zone_intrusion', 'Restricted zone intrusion'], ['object_detection', 'Object detection'], ['line_counting', 'Vehicle and person counting'], ['fire_smoke', 'Smoke and fire']]

export function SettingsDialog({ onClose }: { onClose: () => void }) {
  const preferences = usePreferences((s) => s.preferences)
  const replace = usePreferences((s) => s.replace)
  const setBudget = useWallStore((s) => s.setBudget)
  const wallBudget = useWallStore((s) => s.budget)
  const algorithms = useQuery({ queryKey: ['algorithms'], queryFn: analyticsService.algorithms, enabled: !USE_MOCK, staleTime: 60_000 })
  const algorithmOptions = algorithms.data ? algorithms.data.filter((a) => a.id !== 'noop' && a.available).map((a) => [a.id, a.name]) : DEMO_ALGORITHMS
  const [section, setSection] = useState(sections[0])
  const [saved, setSaved] = useState(true)
  const [connectionStatus, setConnectionStatus] = useState('Network check not run')
  const fileInput = useRef<HTMLInputElement>(null)
  useDialog(onClose)

  const update = <K extends keyof Preferences>(key: K, value: Preferences[K]) => {
    replace({ ...preferences, [key]: value })
    if (key === 'cameraBudget') setBudget(Number(value))
    setSaved(true)
  }

  const downloadPreferences = () => {
    const blob = new Blob([serializePreferences(preferences)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = 'visio-it-preferences.json'
    link.click()
    URL.revokeObjectURL(url)
  }

  const importPreferences = async (file?: File) => {
    if (!file) return
    try {
      const next = parsePreferences(await file.text())
      replace(next)
      setBudget(next.cameraBudget)
      setSaved(true)
    } catch {
      setSaved(false)
    }
    if (fileInput.current) fileInput.current.value = ''
  }

  const toggle = (label: string, checked: boolean, onChange: (value: boolean) => void) => <button type="button" className={`ops-toggle ${checked ? 'is-on' : ''}`} role="switch" aria-checked={checked} aria-label={label} onClick={() => onChange(!checked)}><span /></button>

  return <div className="ops-dialog-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) onClose() }}>
    <section className="ops-settings-dialog" role="dialog" aria-modal="true" aria-labelledby="ops-settings-title">
      <header className="ops-settings-header"><div className="ops-title-icon"><Settings2 aria-hidden="true" /></div><div className="ops-title-copy"><span className="ops-eyebrow">SYSTEM CONFIGURATION</span><h2 id="ops-settings-title">Settings</h2></div><button type="button" className="ops-icon-button" aria-label="Close settings" onClick={onClose}><X /></button></header>
      <div className="ops-settings-layout"><nav className="ops-settings-nav" aria-label="Settings categories">{sections.map((item, index) => <button type="button" key={item} className={section === item ? 'is-active' : ''} onClick={() => setSection(item)}>{index === 0 && <span className="ops-nav-dot" />}{item}</button>)}</nav>
        <div className="ops-settings-body" key={section}>
          <div className="ops-section-heading"><h3>{section}</h3><p>{section === 'Appearance' ? 'Personalize your command center and choose how it behaves.' : `Manage ${section.toLowerCase()} preferences for this workspace.`}</p></div>
          {section === 'Appearance' && <>
            <SettingRow title="Color theme" description="Choose your preferred display"><div className="ops-choice-group" role="group" aria-label="Color theme">{['dark', 'light', 'system'].map(item => <button type="button" key={item} aria-pressed={preferences.theme === item} className={preferences.theme === item ? 'is-selected' : ''} onClick={() => update('theme', item)}>{item[0].toUpperCase() + item.slice(1)}</button>)}</div></SettingRow>
            <SettingRow title="Accent color" description="Used for active controls and highlights"><div className="ops-swatches" role="group" aria-label="Accent color">{ACCENTS.map(item => <button type="button" key={item.id} aria-label={`${item.id} accent`} aria-pressed={preferences.accent === item.id} className={preferences.accent === item.id ? 'is-selected' : ''} style={{ '--swatch-color': item.color } as React.CSSProperties} onClick={() => update('accent', item.id)}>{preferences.accent === item.id && <Check aria-hidden="true" />}</button>)}</div></SettingRow>
            <SettingRow title="Interface density" description="Adjust spacing across the interface"><div className="ops-choice-group" role="group" aria-label="Interface density">{['comfortable', 'compact'].map(item => <button type="button" key={item} aria-pressed={preferences.density === item} className={preferences.density === item ? 'is-selected' : ''} onClick={() => update('density', item)}>{item[0].toUpperCase() + item.slice(1)}</button>)}</div></SettingRow>
            <SettingRow title="Reduce motion" description="Minimize animated interface effects">{toggle('Reduce motion', preferences.reduceMotion, value => update('reduceMotion', value))}</SettingRow>
          </>}
          {section === 'Alerts & sound' && <>
            <SettingRow title="Alarm audio" description="Play sound for critical camera alerts">{toggle('Alarm audio', !preferences.muteAlarms, value => update('muteAlarms', !value))}</SettingRow>
            <SettingRow title="Minimum alert severity" description="Hide lower-priority notifications in the bell"><select aria-label="Minimum alert severity" value={preferences.minimumSeverity} onChange={event => update('minimumSeverity', event.target.value)}><option value="all">All alerts</option><option value="low">Low and above</option><option value="medium">Medium and above</option><option value="high">High and critical only</option></select></SettingRow>
          </>}
          {section === 'Analytics defaults' && <>
            <SettingRow title="Default algorithm" description="Preselected when creating an analysis"><select aria-label="Default algorithm" value={preferences.defaultAlgorithm} onChange={event => update('defaultAlgorithm', event.target.value)}>{algorithmOptions.map(([id, name]) => <option key={id} value={id}>{name}</option>)}</select></SettingRow>
            <SettingRow title="Live video budget" description="Maximum simultaneous live streams"><div className="ops-range"><input aria-label="Live video budget" type="range" min="1" max="25" value={Math.min(25, wallBudget)} onChange={event => update('cameraBudget', Number(event.target.value))} /><output>{Math.min(25, wallBudget)} streams</output></div></SettingRow>
            <SettingRow title="Snapshot refresh" description="Refresh rate for tiles outside the live budget"><select aria-label="Snapshot refresh" value={preferences.snapshotRefresh} onChange={event => update('snapshotRefresh', event.target.value)}>{Object.keys(SNAPSHOT_REFRESH).map(item => <option key={item}>{item}</option>)}</select></SettingRow>
          </>}
          {section === 'Time & region' && (USE_MOCK
            ? <SettingRow title="Time zone" description="Used for the live clock"><select aria-label="Time zone" value={preferences.timezone} onChange={event => update('timezone', event.target.value)}>{TIMEZONES.map(item => <option key={item}>{item}</option>)}</select></SettingRow>
            : <SiteTimezone />)}
          {section === 'Data & retention' && (USE_MOCK ? <>
            <SettingRow title="Event retention" description="Keep event history available for this many days (6 months, 183 days, by default)"><div className="ops-range"><input aria-label="Event retention days" type="range" min="7" max="365" step="7" value={preferences.retentionDays} onChange={event => update('retentionDays', Number(event.target.value))} /><output>{preferences.retentionDays} days</output></div></SettingRow>
            <div className="ops-info-card"><b>Camera recordings</b><p>Recording retention follows each camera&apos;s storage policy. Changing this setting affects event metadata only.</p></div>
          </> : <EvidenceSettingsPanel />)}
          {section === 'Notifications' && (USE_MOCK ? <p className="ops-panel-note">E-mail notifications need the backend: demo mode sends nothing.</p> : <NotificationsSettingsPanel />)}
          {section === 'WhatsApp' && (USE_MOCK ? <p className="ops-panel-note">WhatsApp alerts need the backend: demo mode sends nothing.</p> : <WhatsAppSettingsPanel />)}
          {section === 'Remote access' && (USE_MOCK ? <p className="ops-panel-note">Remote access needs the backend: demo mode connects nothing.</p> : <RemoteAccessSettingsPanel />)}
          {section === 'Hardware' && <>
            <SettingRow title="GPU device" description="GPU shown in System health and the sidebar (saved on the server)"><GpuPicker /></SettingRow>
            <div className="ops-info-card"><b>How GPUs are detected</b><p>AMD via amdgpu sysfs, NVIDIA via nvidia-smi, Intel via RC6 idle residency. Devices without a utilisation sensor are listed but show no load.</p></div>
          </>}
          {section === 'Connection' && <>
            <ConnectionStatus />
            <div className="ops-info-card"><b>Network diagnostics</b><p role="status">{connectionStatus}</p><button type="button" className="ops-secondary-button" onClick={() => setConnectionStatus(navigator.onLine ? `Browser network available · checked ${new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` : 'Browser is offline. Check your network connection.')}>Check network</button></div>
          </>}
          {section === 'Account' && <>
            <SettingRow title="Signed in as" description="Workspace account"><span className="ops-account-name"><AdminName /> <small><RoleLabel /></small></span></SettingRow>
            <div className="ops-info-card"><b>E-mail alerts</b><p>E-mail alerts are sent per department. An administrator sets the mail server under Notifications and the addresses under Departments.</p></div>
            <div className="ops-info-card"><b>Session security</b><p>Your account is protected by your organization&apos;s sign-in policy. Contact your workspace administrator to review account sessions.</p></div>
          </>}
          {section === 'Export / import' && <>
            <div className="ops-info-card"><b>Export preferences</b><p>Download a JSON backup of your display, alert, and analytics preferences.</p><button type="button" className="ops-secondary-button" onClick={downloadPreferences}><Download aria-hidden="true" />Export settings</button></div>
            <div className="ops-info-card"><b>Import preferences</b><p>Restore preferences from a Visio-IT VMS JSON settings file.</p><input ref={fileInput} className="ops-file-input" type="file" accept="application/json,.json" aria-label="Choose settings file" onChange={event => void importPreferences(event.target.files?.[0])} /><button type="button" className="ops-secondary-button" onClick={() => fileInput.current?.click()}><Upload aria-hidden="true" />Choose file</button>{!saved && <span className="ops-error-text" role="alert">That file could not be read as valid settings.</span>}</div>
          </>}
          {section === 'About' && <><div className="ops-about-card"><BrandLogo size={48} decorative /><div><b>Visio-IT VMS</b><p>Video operations console · © 2026 VisioIT Solutions</p><span>Version {APP_VERSION} · Apache License 2.0</span></div></div>
            <div className="ops-info-card"><b>Licences and notices</b><p>Use only cameras you are authorised to monitor and follow the privacy laws that apply. Everything runs on this PC.</p>
              <div className="about-legal-links">{[['NOTICE.txt', 'Responsible use & privacy'], ['LICENSE.txt', 'Licence (Apache-2.0)'], ['THIRD_PARTY_NOTICES.txt', 'Third-party notices'], ['SECURITY.md', 'Security']].map(([file, label]) => <a key={file} href={`/legal/${file}`} target="_blank" rel="noreferrer">{label}</a>)}</div></div></>}
        </div>
      </div>
      <footer className="ops-settings-footer"><span><i className={saved ? 'is-saved' : ''} />{saved ? 'Changes saved automatically' : 'Import failed'}</span><button type="button" className="ops-primary-button" onClick={onClose}>Done</button></footer>
    </section>
  </div>
}

function SettingRow({ title, description, children }: { title: string; description: string; children: React.ReactNode }) {
  return <div className="ops-setting-row"><div className="ops-setting-copy"><b>{title}</b><small>{description}</small></div><div className="ops-setting-control">{children}</div></div>
}
