import type { Metadata } from 'next'
import SiteMap from '@/components/site-map'

export const metadata: Metadata = {
  title: 'Site map | Visio-IT VMS',
  description: 'Explore camera locations and manage the facility floor plan.',
}

export default function MapPage() {
  return <SiteMap />
}
