import type { Metadata } from 'next'
import { UsersRoute } from '@/components/operations-pages'

export const metadata: Metadata = { title: 'Users | Visio-IT VMS' }

export default function UsersPage() {
  return <UsersRoute />
}
