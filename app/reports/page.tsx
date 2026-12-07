import type { Metadata } from 'next'
import { ReportsRoute } from '@/components/operations-pages'

export const metadata: Metadata = { title: 'Reports | Visio-IT VMS' }

export default function ReportsRoutePage() {
  return <ReportsRoute />
}
