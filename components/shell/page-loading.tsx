import { LoaderCircle } from 'lucide-react'

export function PageLoading() {
  return <div className="page-message" role="status"><LoaderCircle className="spin" aria-hidden="true" /><p>Loading…</p></div>
}
