import type { Metadata } from 'next'
import GroupsManager from '@/components/groups-manager'

export const metadata: Metadata = {
  title: 'Camera groups | Visio-IT VMS',
  description: 'Organize cameras by site and operational zone.',
}

export default function GroupsPage() {
  return <GroupsManager />
}
