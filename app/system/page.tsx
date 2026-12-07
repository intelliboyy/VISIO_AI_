import type { Metadata } from 'next'
import { SystemHealthRoute } from '@/components/operations-pages'

export const metadata: Metadata = { title: 'System health | Visio-IT VMS' }

export default function SystemHealthPage() {
  return <SystemHealthRoute />
}
