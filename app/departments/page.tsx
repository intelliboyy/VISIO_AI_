import type { Metadata } from 'next'
import { DepartmentsRoute } from '@/components/operations-pages'

export const metadata: Metadata = { title: 'Departments | Visio-IT VMS' }

export default function DepartmentsPage() {
  return <DepartmentsRoute />
}
