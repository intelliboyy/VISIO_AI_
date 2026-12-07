import type { Metadata } from 'next'
import { AuditRoute } from '@/components/operations-pages'

export const metadata: Metadata = { title: 'Audit log | Visio-IT VMS' }

export default function AuditPage() {
  return <AuditRoute />
}
