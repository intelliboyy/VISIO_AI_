'use client'

// Profile-driven names used across the shell (replace the demo "Northstar Manufacturing" / "Jordan Davis").
import { useProfile, useProfileDialog } from '@/lib/services/profile'

export function OrgName() { return <>{useProfile().organization}</> }
export function OrgInitial() { return <>{useProfile().orgInitial}</> }
export function AdminName() { return <>{useProfile().name}</> }
export function RoleLabel() { return <>{useProfile().roleLabel}</> }

/** Avatar with the admin's initials; click = edit name / organization. */
export function AdminAvatar({ className }: { className: string }) {
  const p = useProfile()
  const open = useProfileDialog((s) => s.setOpen)
  return <button type="button" className={className} aria-label={`${p.name} — edit profile`} title={`${p.name} · ${p.organization}`} onClick={() => open(true)}>{p.initials}</button>
}

/** Dashboard user button (avatar + name + role). */
export function AdminButton({ className, children }: { className: string; children?: React.ReactNode }) {
  const p = useProfile()
  const open = useProfileDialog((s) => s.setOpen)
  return <button type="button" className={className} onClick={() => open(true)} title="Your account: name, password, sign out">
    <span className="avatar">{p.initials}</span><span className="user-name">{p.name}<small>{p.roleLabel}</small></span>{children}
  </button>
}
