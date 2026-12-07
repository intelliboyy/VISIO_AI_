import type { Metadata } from 'next'
import { Suspense } from 'react'
import CameraAdmin from '@/components/camera-admin'
import { PageLoading } from '@/components/shell/page-loading'

export const metadata: Metadata = { title: 'Cameras | Visio-IT VMS' }

// ?camera=<camera id> opens that camera's editor.
export default function CamerasPage() {
  return <Suspense fallback={<PageLoading />}><CameraAdmin /></Suspense>
}
