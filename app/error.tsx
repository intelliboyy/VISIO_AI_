'use client'

// A screen that throws while rendering shows this instead of blanking the app; the shell and navigation keep working.
import { useEffect } from 'react'
import Link from 'next/link'
import { TriangleAlert } from 'lucide-react'

export default function PageError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  useEffect(() => { console.error(error) }, [error])
  return <div className="page-message" role="alert"><TriangleAlert aria-hidden="true" /><h1>This screen ran into a problem</h1><p>{error.message || 'Unexpected error'}</p>
    <div><button type="button" className="button-primary" onClick={reset}>Try again</button><Link className="button-secondary" href="/">Back to the dashboard</Link></div></div>
}
