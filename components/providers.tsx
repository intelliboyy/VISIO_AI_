'use client'

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import CameraSync from '@/components/camera-sync'
import RealtimeBridge from '@/components/realtime-bridge'
import ProfileSetup from '@/components/profile-setup'
import AuthGate from '@/components/auth-gate'
import AppShell from '@/components/shell/app-shell'
import dynamic from 'next/dynamic'
import { useEvidence } from '@/lib/stores/evidence-store'

const EvidenceDialog = dynamic(() => import('@/components/events/EvidenceDialog'), { ssr: false })

/** The evidence dialog's code loads the first time somebody opens an event. */
function Evidence() {
  return useEvidence((s) => s.eventId) ? <EvidenceDialog /> : null
}

export default function Providers({ children }: { children: ReactNode }) {
  const [client] = useState(() => new QueryClient({ defaultOptions: { queries: { refetchOnWindowFocus: false } } }))
  return <QueryClientProvider client={client}><AuthGate><CameraSync /><RealtimeBridge /><AppShell>{children}</AppShell><ProfileSetup /><Evidence /></AuthGate></QueryClientProvider>
}
