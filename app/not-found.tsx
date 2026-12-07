import Link from 'next/link'
import { SearchX } from 'lucide-react'

export default function NotFound() {
  return <div className="page-message"><SearchX aria-hidden="true" /><h1>Page not found</h1><p>This address does not match any screen. Use the navigation, or go back to the dashboard.</p><Link className="button-primary" href="/">Back to the dashboard</Link></div>
}
