import type { Metadata } from 'next'
import { Suspense } from 'react'
import { PageLoading } from '@/components/shell/page-loading'
import SessionFromQuery from './session-from-query'

export const metadata: Metadata = {
  title: 'Analytics session | Visio-IT VMS',
  description: 'Live analytics: overlays, camera health and events.',
}

// /analytics/session/?id=<session id>. The id is read in the browser (useSearchParams needs a Suspense boundary
// when the page is prerendered for the static export).
export default function AnalyticsSessionPage() {
  return <Suspense fallback={<PageLoading />}><SessionFromQuery /></Suspense>
}
