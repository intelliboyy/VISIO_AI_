'use client'

// Page-level role guard for deep links (the sidebar already hides what a role cannot use; the server enforces it).
import Link from 'next/link'
import { ShieldCheck } from 'lucide-react'
import type { ReactNode } from 'react'
import { ROLE_LABEL, useCan, type Role } from '@/lib/services/auth'

export function RequireRole({ role, children }: { role: Role; children: ReactNode }) {
  if (useCan(role)) return <>{children}</>
  return <div className="page-message" role="alert"><ShieldCheck aria-hidden="true" /><h1>{ROLE_LABEL[role]} access needed</h1>
    <p>Your account cannot open this page. Ask an administrator for access.</p><Link className="button-primary" href="/">Back to the dashboard</Link></div>
}
