import type { Metadata } from 'next'
import { Suspense } from 'react'
import QuickSetup from '@/components/analytics/QuickSetup'
import { PageLoading } from '@/components/shell/page-loading'
import { RequireRole } from '@/components/shell/require-role'

export const metadata: Metadata = {
  title: 'New analysis | Visio-IT VMS',
  description: 'Pick a detection and cameras, then start — no configuration required.',
}

// ?cameraIds=<id,id> preselects cameras.
export default function NewAnalyticsPage() {
  return <RequireRole role="operator"><Suspense fallback={<PageLoading />}><QuickSetup /></Suspense></RequireRole>
}
