import type { Metadata } from 'next'
import { Suspense } from 'react'
import LiveWall from '@/components/live-wall'
import { PageLoading } from '@/components/shell/page-loading'

export const metadata: Metadata = { title: 'Live wall | Visio-IT VMS' }

// ?focus=<camera id> is read in the browser (useSearchParams needs a Suspense boundary for the static export).
export default function MonitorPage() {
  return <Suspense fallback={<PageLoading />}><LiveWall /></Suspense>
}
