'use client'

import { useSearchParams } from 'next/navigation'
import SessionView from '@/components/analytics/SessionView'

export default function SessionFromQuery() {
  const id = useSearchParams().get('id') ?? ''
  return <SessionView key={id} sessionId={id} />
}
